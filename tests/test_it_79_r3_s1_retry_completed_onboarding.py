"""IT-79R3S1: Retry completed onboarding through both authenticated HTTP paths.

IT-79R1S2 uses no approved signup offer. IT-79R2S4 uses a synthetic
seven-credit invitation. Compare durable effects after identical POSTs.
"""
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
IDENTITY = "user_it79_retry"
EMAIL = "retry@example.test"
SESSION = "synthetic-it79-retry"
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
DETAILS = {
    "display_name": "Casey Morgan",
    "phone_number": "12025550179",
    "account_display_name": "Morgan Appraisal",
    "primary_contact_name": "Casey Morgan",
    "primary_contact_email": EMAIL,
}


@pytest.fixture
def customer(tmp_path, monkeypatch):
    path = tmp_path / "retry.sqlite3"
    for key, value in {
        "UAD_CUSTOMER_STORE": str(path),
        "UAD_DEPLOYMENT_ENVIRONMENT": "test",
        "UAD_ACTIVATION_MAX_FAILURES": "3",
        "UAD_ACTIVATION_WINDOW_SECONDS": "60",
        "WORKOS_CLIENT_ID": "client_test_it79",
        "WORKOS_API_KEY": "sk_test_it79",
        "WORKOS_COOKIE_PASSWORD": PASSWORD,
        "WORKOS_REDIRECT_URI": ORIGIN + "/auth/callback",
    }.items():
        monkeypatch.setenv(key, value)
    for name in ("workos_identity_account_links", "user_accounts", "companies",
                 "authorized_company_ids_by_workos_user"):
        monkeypatch.setattr(main.app.state, name, {})

    cycles = CycleStore()
    assert cycles.store.path == path.resolve()
    cycles.initialize()

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    def load_session(*, session_data, cookie_password):
        assert session_data == SESSION and cookie_password == PASSWORD
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(
            authenticated=True,
            user={"id": IDENTITY, "email": EMAIL, "email_verified": True},
        ))

    workos = Mock()
    loader = workos.return_value.user_management.load_sealed_session
    loader.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        client.cookies.set(main.SESSION_COOKIE_NAME, SESSION)
        yield client, cycles, loader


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


@pytest.mark.parametrize("pathway", ["signup", "invitation"])
def test_it_79_r3_s1_retry_completed_onboarding(customer, pathway):
    client, cycles, loader = customer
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
            f"IT-79R3S1: {pathway} completion returned HTTP {response.status_code}"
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

    repeated = complete()
    assert repeated == first, "IT-79R3S1: retry changed the onboarding outcome"
    after = snapshot(store.path)
    for table in before:
        assert after[table] == before[table], f"IT-79R3S1: retry changed {table}"
    assert cycles.available_credits(account_id) == credits
