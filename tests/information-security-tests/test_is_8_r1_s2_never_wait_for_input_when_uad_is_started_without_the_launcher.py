"""IS-8R1S2: Direct startup must never prompt or use incomplete credentials."""

import builtins
import getpass
from io import BytesIO
import logging
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet


ROOT = Path(__file__).resolve().parents[2]
API = "UAD_PAYMENT_PROVIDER_API_KEY"
SIGNING = "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET"
MERCHANT = "UAD_PAYMENT_MERCHANT_ACCOUNT_ID"
MODE = "UAD_PAYMENT_ENVIRONMENT"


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
                       headers={**headers, "Idempotency-Key": "is8-r1-s2"})


def probe(missing):
    # This interpreter exits after one case. Install guards before importing UAD.
    prompts = []

    def forbidden(*args, **kwargs):
        prompts.append(True)
        raise AssertionError("IS-8R1S2: direct startup requested interactive input")

    builtins.input = getpass.getpass = forbidden
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    sys.path.insert(0, str(ROOT))
    assert missing not in os.environ
    from fastapi.testclient import TestClient
    from app import main
    from app.api import customer_validation_entry as entry

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    main.customer_rdf_store.urlopen = available
    workos = Mock(side_effect=AssertionError("WorkOS must not be initialized"))
    main.WorkOSClient = workos
    # A reachable adapter alone cannot authorize using a missing setting.
    provider = Mock(notification_header="Payment-Signature")
    provider.merchant_environment = "sandbox"
    provider.merchant_account_id = "merchant_is8_probe"
    provider.create_checkout.side_effect = RuntimeError("unexpected checkout")
    provider.verify_notification.side_effect = RuntimeError("unexpected verification")
    entry._checkout_provider = provider

    with TestClient(main.app, follow_redirects=False, raise_server_exceptions=False) as client:
        print("IS8_STARTUP_FINISHED", file=sys.stderr, flush=True)
        if missing.startswith("WORKOS_"):
            response = client.get("/login")
        elif missing == SIGNING:
            response = client.post("/payment-notifications", content=b"{}",
                                   headers={"Payment-Signature": "dummy-signature"})
        else:
            response = checkout(client, entry)
        for name in (KEYS - {missing, MODE}):
            assert supplied[name] not in response.text + str(response.headers), (
                f"IS-8R1S2: response exposed {name}"
            )
        failures = []
        if prompts:
            failures.append("interactive input requested")
        if workos.called or provider.create_checkout.called or provider.verify_notification.called:
            failures.append("attempted a credential-dependent operation")
        if response.status_code != 503:
            failures.append(f"expected HTTP 503, received {response.status_code}")
        if failures:
            print("IS8_FAILURE " + ", ".join(failures), file=sys.stderr)
            return 1
    return 0


KEYS = {
    "WORKOS_API_KEY", "WORKOS_CLIENT_ID", "WORKOS_COOKIE_PASSWORD",
    "WORKOS_REDIRECT_URI", API, SIGNING, MERCHANT, MODE,
}


@pytest.mark.parametrize("missing", sorted(KEYS))
def test_is_8_r1_s2_direct_start_never_prompts(tmp_path, missing):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE", "PATHEXT",
    }}
    values = {
        "WORKOS_API_KEY": "sk_test_workos_is8_dummy",
        "WORKOS_CLIENT_ID": "client_is8_dummy",
        "WORKOS_COOKIE_PASSWORD": Fernet.generate_key().decode("ascii"),
        "WORKOS_REDIRECT_URI": "http://localhost:4000/auth/callback",
        API: "sk_test_is8_provider_dummy",
        SIGNING: "whsec_is8_dummy",
        MERCHANT: "merchant_is8_probe",
        MODE: "sandbox",
    }
    del values[missing]
    env.update(values, TEMP=str(tmp_path), TMP=str(tmp_path),
               UAD_CUSTOMER_STORE=str(tmp_path / "isolated.sqlite3"))
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-u", str(Path(__file__).resolve()), missing],
            cwd=tmp_path, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            errors="replace", timeout=45, check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"IS-8R1S2: direct startup or operation timed out without {missing}")
    output = result.stdout
    for name, value in values.items():
        if name != MODE and value in output:
            pytest.fail(f"IS-8R1S2: process output exposed {name}")
    startup, marker, _ = output.partition("IS8_STARTUP_FINISHED")
    assert marker, f"IS-8R1S2: direct startup did not finish\n{output}"
    problems = []
    if result.returncode:
        problems.append(output.strip())
    if missing not in startup:
        problems.append(f"startup diagnostic did not name {missing}")
    assert not problems, "IS-8R1S2: " + "\n".join(problems)


if __name__ == "__main__":
    supplied = {name: os.environ[name] for name in KEYS if name in os.environ}
    raise SystemExit(probe(sys.argv[1]))
