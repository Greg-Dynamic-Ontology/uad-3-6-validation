"""IT-79R3S3: A returning customer keeps completed onboarding across restart."""
import os
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workos.session import unseal_data
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from app import main
from app.services.account_cycle_validation import CycleStore
from app.services.customer_invitations import CustomerInvitationTerms, issue_customer_invitation


ORIGIN = "https://testserver"
IDENTITY = "user_it79_restart"
EMAIL = "restart@example.test"
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
DETAILS = {
    "display_name": "Casey Morgan",
    "phone_number": "12025550179",
    "account_display_name": "Morgan Appraisal",
    "primary_contact_name": "Casey Morgan",
    "primary_contact_email": EMAIL,
}


def snapshot(path):
    """Read committed business records independently of the request connection."""
    tables = (
        "entry_users", "entry_accounts", "entry_memberships",
        "customer_signup_accounts", "customer_signup_grants",
        "customer_invitation_activations", "cv_credit_lots", "cv_credit_history",
    )
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        existing = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            if table in existing else []
            for table in tables
        }


def onboard(client, cycles, loader, pathway):
    store = cycles.store
    assert not any(snapshot(store.path).values())
    if pathway == "signup":
        endpoint = "/account/setup"
        payload = {"user_data": {**DETAILS, "account_type": "solo"}}
        credits = 0
    else:
        credits = 7
        invitation = issue_customer_invitation(
            store, recipient_email=EMAIL, recipient_name=DETAILS["display_name"],
            issued_by="authorized-admin", now=datetime.now(timezone.utc),
            terms=CustomerInvitationTerms(grant_credits=credits, lifetime=timedelta(days=14)),
        )
        endpoint = "/invitations/activate"
        payload = {**DETAILS, "invitation_id": invitation.invitation_id,
                   "activation_code": invitation.activation_code}

    body = json.dumps(payload).encode()
    headers = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}

    def complete():
        loader.reset_mock()
        response = client.post(endpoint, content=body, headers=headers)
        assert response.status_code in (200, 201), (
            f"IT-79R3S3: {pathway} completion returned HTTP {response.status_code}"
        )
        assert loader.called, "Each completion must verify the session"
        return response.json()

    first = complete()
    user_id = first["user_account_id"]
    account_id = first["customer_account_id"]
    assert user_id and account_id and first["landing_url"] == "/"
    before = snapshot(store.path)
    assert [u["workos_user_id"] for u in before["entry_users"]] == [IDENTITY]
    assert before["entry_users"][0]["user_account_id"] == user_id
    assert [(a["customer_account_id"], a["active"]) for a in before["entry_accounts"]] == [
        (account_id, 1)
    ]
    assert [(m["customer_account_id"], m["user_account_id"], m["role"], m["active"])
            for m in before["entry_memberships"]] == [(account_id, user_id, "owner", 1)]
    assert cycles.available_credits(account_id) == credits
    assert not before["customer_signup_grants"]
    if pathway == "signup":
        assert len(before["customer_signup_accounts"]) == 1
        assert not before["customer_invitation_activations"]
        assert not before["cv_credit_lots"] and not before["cv_credit_history"]
    else:
        assert len(before["customer_invitation_activations"]) == 1
        activation = before["customer_invitation_activations"][0]
        assert activation["invitation_id"] == invitation.invitation_id
        assert activation["customer_account_id"] == account_id
        assert activation["user_account_id"] == user_id
        assert activation["granted_credits"] == credits
        assert len(before["cv_credit_lots"]) == len(before["cv_credit_history"]) == 1
        grant = json.loads(before["cv_credit_history"][0]["document"])
        assert grant["invitation_id"] == invitation.invitation_id
        assert grant["quantity"] == credits

    if pathway == "invitation":
        # Model a partially used lot so restoring the original grant cannot pass.
        with store.connection() as db:
            assert db.execute(
                "UPDATE cv_credit_lots SET remaining=4 WHERE account_id=? AND remaining=7",
                (account_id,),
            ).rowcount == 1
    assert cycles.available_credits(account_id) == (4 if credits else 0)


def run_phase(phase, pathway):
    cycles = CycleStore()
    path = Path(os.environ["UAD_CUSTOMER_STORE"])
    assert cycles.store.path == path.resolve()
    if phase == "return":
        assert path.is_file()
    cycles.initialize()

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    def load_session(*, session_data, cookie_password):
        data = unseal_data(session_data, cookie_password)
        assert data["access_token"] == phase + "-access"
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(
            authenticated=True, user=data["user"],
        ))

    main.customer_rdf_store.urlopen = available
    main.WorkOSClient = Mock()
    manager = main.WorkOSClient.return_value.user_management
    manager.authenticate_with_code.return_value = SimpleNamespace(
        user=SimpleNamespace(to_dict=lambda: {
            "id": IDENTITY, "email": EMAIL, "email_verified": True,
        }),
        access_token=phase + "-access", refresh_token=phase + "-refresh", impersonator=None,
    )
    loader = manager.load_sealed_session
    loader.side_effect = load_session
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        assert not client.cookies
        callback = client.get("/auth/callback", params={"code": phase})
        assert callback.status_code == 303
        manager.authenticate_with_code.assert_called_once_with(code=phase)
        assert client.cookies.get(main.SESSION_COOKIE_NAME)
        if phase == "first":
            onboard(client, cycles, loader, pathway)
            return

        assert callback.headers["location"] in ("/", ORIGIN + "/")
        response = client.get("/account/context")
        assert response.status_code == 200 and loader.called
        assert "x-uad-account-setup" not in response.headers
        context = response.json()
        rows = snapshot(path)
        account_id = rows["entry_accounts"][0]["customer_account_id"]
        assert context["user_account_id"] == rows["entry_users"][0]["user_account_id"]
        assert [a["customer_account_id"] for a in context["accounts"]] == [account_id]
        assert cycles.available_credits(account_id) == (4 if pathway == "invitation" else 0)

        # Exercise the linked-identity gate without submitting an appraisal.
        probe = client.post("/validate/uad36", json=None)
        assert probe.status_code != 303 or probe.headers.get("location") != "/account/setup", (
            f"IT-79R3S3: {pathway} customer sent back to account setup after restart"
        )
        assert probe.status_code in (422, 403), f"Unexpected gate response {probe.status_code}"
        if probe.status_code == 403:
            assert "phone" in probe.json()["detail"].lower()


@pytest.mark.parametrize("pathway", ["signup", "invitation"])
def test_it_79_r3_s3_preserve_completed_onboarding_across_restart(tmp_path, pathway):
    path = tmp_path / "customer.sqlite3"
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("WORKOS_", "UAD_", "PYTHONOPTIMIZE"))}
    env.update({
        "UAD_CUSTOMER_STORE": str(path),
        "UAD_DEPLOYMENT_ENVIRONMENT": "test",
        "UAD_ACTIVATION_MAX_FAILURES": "3",
        "UAD_ACTIVATION_WINDOW_SECONDS": "60",
        "WORKOS_CLIENT_ID": "client_test_it79",
        "WORKOS_API_KEY": "sk_test_it79",
        "WORKOS_COOKIE_PASSWORD": PASSWORD,
        "WORKOS_REDIRECT_URI": ORIGIN + "/auth/callback",
    })

    def run(phase):
        return subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), phase, pathway],
            cwd=Path(__file__).resolve().parents[1], env=env, timeout=60,
            capture_output=True, text=True, errors="replace",
        )

    first = run("first")
    assert first.returncode == 0, first.stderr
    before = snapshot(path)
    returned = run("return")
    for table, rows in snapshot(path).items():
        assert rows == before[table], f"IT-79R3S3: restart changed {table}"
    assert returned.returncode == 0, returned.stderr


if __name__ == "__main__":
    run_phase(sys.argv[1], sys.argv[2])
