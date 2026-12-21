"""IS-8R2S1: Startup settings survive environment changes until restart."""

import base64
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[2]


def settings(version):
    # Synthetic values only. Both versions stay in the sandbox.
    host = "localhost" if version == "a" else "127.0.0.1"
    return {
        "WORKOS_API_KEY": f"dummy-workos-{version}",
        "WORKOS_CLIENT_ID": f"client_dummy_{version}",
        "WORKOS_COOKIE_PASSWORD": base64.urlsafe_b64encode(
            version.encode("ascii") * 32
        ).decode("ascii"),
        "WORKOS_REDIRECT_URI": f"http://{host}:4000/auth/callback",
        "UAD_PAYMENT_ENVIRONMENT": "sandbox",
        "UAD_PAYMENT_MERCHANT_ACCOUNT_ID": f"dummy-merchant-{version}",
        "UAD_PAYMENT_PROVIDER_API_KEY": f"dummy-provider-{version}",
        "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET": f"dummy-signing-{version}",
    }


def checkout(client, entry):
    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.services.customer_accounts import CustomerAccountRole

    account = {"customer_account_id": "is8-account"}
    store = CustomerValidationStore()
    assert store.path == Path(os.environ["UAD_CUSTOMER_STORE"]).resolve()
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   ("admin", "identity", "IS8 Admin", "12025550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                   ("is8-account", "IS8 Test", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   ("is8-account", "admin", CustomerAccountRole.BILLING_ADMINISTRATOR.value, 1))
    entry._verified_identity = lambda request: {"id": "identity"}
    headers = {"Origin": str(client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"}
    quote = client.post("/credit-quotes", headers=headers,
                        json={**account, "package_id": "uad-credits-100"})
    assert quote.status_code == 201, "SETUP: quote creation failed"
    quote_id = quote.json()["quote_id"]
    accepted = client.post(f"/credit-quotes/{quote_id}/accept", headers=headers, json=account)
    assert accepted.status_code == 200, "SETUP: quote acceptance failed"
    return client.post("/credit-checkouts", json={**account, "quote_id": quote_id},
                       headers={**headers, "Idempotency-Key": "is8-r2-s1"})


def probe(version, mutation):
    sys.path.insert(0, str(ROOT))
    expected = settings(version)
    assert all(os.environ.get(k) == v for k, v in expected.items())
    from fastapi.testclient import TestClient
    from app import main
    from app.api import customer_validation_entry as entry

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    main.customer_rdf_store.urlopen = available
    workos = Mock()
    main.WorkOSClient = workos
    manager = workos.return_value.user_management
    manager.get_authorization_url.return_value = "https://login.example.test/authorize"
    manager.load_sealed_session.return_value.authenticate.return_value.authenticated = False

    # The current provider interface exposes merchant binding and key
    # availability. It does not pass raw secrets to individual operations.
    provider = Mock(notification_header="Payment-Signature")
    provider.merchant_account_id = expected["UAD_PAYMENT_MERCHANT_ACCOUNT_ID"]
    provider.merchant_environment = "sandbox"
    provider.allowed_checkout_origins = ("https://payments.example.test",)
    provider.create_checkout.return_value = {
        "checkout_id": "isolated-checkout",
        "checkout_url": "https://payments.example.test/checkout/isolated",
        "merchant_account_id": provider.merchant_account_id,
        "merchant_environment": "sandbox",
    }
    provider.verify_notification.side_effect = ValueError("invalid test notification")
    entry._checkout_provider = provider

    failures = []
    with TestClient(main.app, follow_redirects=False) as client:
        # Do not prime a request-time cache. Mutate only after startup completed.
        if mutation == "replace":
            os.environ.update(settings("b"))
        elif mutation == "remove":
            for name in expected:
                os.environ.pop(name, None)

        login = client.get("/login")
        if login.status_code != 303 or manager.get_authorization_url.call_count != 1:
            failures.append("sign-in unavailable")
        elif manager.get_authorization_url.call_args.kwargs.get("redirect_uri") != expected["WORKOS_REDIRECT_URI"]:
            failures.append("callback changed")

        client.cookies.set(main.SESSION_COOKIE_NAME, "dummy-sealed-session")
        context = client.get("/account/context")
        if context.status_code != 401 or manager.load_sealed_session.call_count != 1:
            failures.append("session verification skipped")
        elif manager.load_sealed_session.call_args.kwargs.get("cookie_password") != expected["WORKOS_COOKIE_PASSWORD"]:
            failures.append("cookie key changed")
        if not workos.called or any(
            call.kwargs.get("api_key") != expected["WORKOS_API_KEY"]
            or call.kwargs.get("client_id") != expected["WORKOS_CLIENT_ID"]
            for call in workos.call_args_list
        ):
            failures.append("WorkOS credentials unavailable or changed")
        client.cookies.clear()

        payment = checkout(client, entry)
        if payment.status_code != 201 or provider.create_checkout.call_count != 1:
            failures.append(f"checkout did not use startup configuration (HTTP {payment.status_code})")
        notice = client.post("/payment-notifications", content=b"{}",
                             headers={"Payment-Signature": "dummy-invalid"})
        if notice.status_code != 401 or provider.verify_notification.call_count != 1:
            failures.append(f"notification verifier unavailable (HTTP {notice.status_code})")

    if failures:
        print("IS-8R2S1: " + ", ".join(failures))
        return 1
    print("IS-8R2S1 checked " + version)
    return 0


@pytest.mark.parametrize("mutation", ["replace", "remove"])
def test_is_8_r2_s1_use_the_credentials_that_were_supplied_at_startup(tmp_path, mutation):
    problems = []
    # Always execute the restart control, even when the initial run is RED.
    for version, action in [("a", mutation), ("b", "unchanged")]:
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "SYSTEMDRIVE", "COMSPEC",
        }}
        env.update(settings(version), TEMP=str(tmp_path), TMP=str(tmp_path),
                   UAD_CUSTOMER_STORE=str(tmp_path / f"isolated-{version}.sqlite3"))
        result = subprocess.run(
            [sys.executable, "-B", "-u", str(Path(__file__).resolve()), version, action],
            cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace", timeout=45,
        )
        if result.returncode or f"IS-8R2S1 checked {version}" not in result.stdout:
            message = result.stdout[-1300:]
            for generation in ("a", "b"):
                for value in settings(generation).values():
                    message = message.replace(value, "[redacted]")
            problems.append(f"{action} (exit {result.returncode}): {message}")
    assert not problems, "\n".join(problems)


if __name__ == "__main__":
    raise SystemExit(probe(*sys.argv[1:]))
