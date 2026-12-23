"""IT-85R1S3: Keep signup recoverable when the registry cannot be checked.

Proposed contract: retain the solo account, return verification_status=pending,
and expose pending evidence through the existing account verification reader.
POST /account/appraiser-verification/retry takes only the customer account ID.
The signed-in owner supplies no signup fields or registry assertions on retry.
"""
from contextlib import closing
import sqlite3
from datetime import datetime, timezone
from io import BytesIO
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from app import main
from app.services.account_cycle_validation import CycleStore


ORIGIN = "https://testserver"
IDENTITY = "user_it85_license"
EMAIL = "license@example.test"
SESSION = "synthetic-it85-license"
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
DETAILS = {
    "display_name": "Casey Morgan",
    "phone_number": "12025550179",
    "account_display_name": "Morgan Appraisal",
    "primary_contact_name": "Casey Morgan",
    "primary_contact_email": EMAIL,
}


def assert_no_grant(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("cv_credit_lots", "cv_credit_history"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_signup_grants'"
        ).fetchone():
            assert not db.execute("SELECT 1 FROM customer_signup_grants").fetchone()


def account_snapshot(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                     for table in ("entry_users", "entry_accounts", "entry_memberships",
                                   "customer_signup_accounts"))


@pytest.mark.parametrize("outage", ["timeout", "unconfigured"])
def test_it_85_r1_s3_keep_signup_recoverable(tmp_path, monkeypatch, outage):
    path = tmp_path / "license.sqlite3"
    for key, value in {
        "UAD_CUSTOMER_STORE": str(path),
        "UAD_DEPLOYMENT_ENVIRONMENT": "test",
        "UAD_ACTIVATION_MAX_FAILURES": "3",
        "UAD_ACTIVATION_WINDOW_SECONDS": "60",
        "WORKOS_CLIENT_ID": "client_test_it85",
        "WORKOS_API_KEY": "sk_test_it85",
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

    number, state = "000853", "CO"
    headers = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
    queries = []

    def unavailable(license_number, issuing_state):
        queries.append((license_number, issuing_state))
        raise TimeoutError("synthetic ASC timeout")

    registry = SimpleNamespace(lookup=unavailable) if outage == "timeout" else None
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        client.cookies.set(main.SESSION_COOKIE_NAME, SESSION)
        response = client.post("/account/setup", headers=headers, json={
            "user_data": {**DETAILS, "account_type": "solo",
                          "license_number": number, "issuing_state": state},
        })
        assert loader.called
        if outage == "timeout":
            assert queries and all(q == (number, state) for q in queries)

    assert_no_grant(path)
    store = CycleStore().store
    assert store.path == path.resolve()
    person = store.user_for_identity(IDENTITY)
    assert person is not None, (
        f"IT-85R1S3: {outage} returned HTTP {response.status_code} and lost signup. "
        "Expected a saved identity and pending verification for retry."
    )
    assert person["display_name"] == DETAILS["display_name"]
    accounts = store.accounts_for_user(person["user_account_id"])
    assert len(accounts) == 1 and "owner" in accounts[0]["roles"]
    account_id = accounts[0]["customer_account_id"]
    pending = store.appraiser_verification_for_account(account_id)
    assert pending and pending["status"] == "pending"
    assert pending["verified"] is False
    assert pending["customer_account_id"] == account_id
    assert pending["license_number"] == number and pending["issuing_state"] == state
    assert not pending.get("verification_date") and not pending.get("record_reference")
    assert response.status_code in (201, 202)
    assert response.json()["verification_status"] == "pending"
    assert response.json()["customer_account_id"] == account_id
    assert response.json()["user_account_id"] == person["user_account_id"]
    before = account_snapshot(path)
    assert all(len(rows) == 1 for rows in before)

    reference = f"urn:example:asc:CO:{uuid4().hex}"
    queries.clear()

    def restored(license_number, issuing_state):
        queries.append((license_number, issuing_state))
        return {"license_number": number, "issuing_state": state, "status": "active",
                "name": DETAILS["display_name"], "record_reference": reference}

    monkeypatch.setattr(main.app.state, "asc_registry", SimpleNamespace(lookup=restored))
    # IS-8 consumes secrets at startup. Provision the second lifespan independently.
    monkeypatch.setenv("WORKOS_API_KEY", "sk_test_it85")
    monkeypatch.setenv("WORKOS_COOKIE_PASSWORD", PASSWORD)
    loader.reset_mock()
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        client.cookies.set(main.SESSION_COOKIE_NAME, SESSION)
        start = datetime.now(timezone.utc).date()
        retry = client.post("/account/appraiser-verification/retry", headers=headers,
                            json={"customer_account_id": account_id})
        end = datetime.now(timezone.utc).date()
        assert loader.called, "Retry must authenticate the returning customer"
        assert retry.status_code == 200
        assert queries and all(q == (number, state) for q in queries)

    after = account_snapshot(path)
    assert after[:2] + after[3:] == before[:2] + before[3:]
    owner = (account_id, person["user_account_id"], "owner", 1)
    assert before[2] == [owner]
    assert sorted(after[2]) == sorted([owner] + [
        (account_id, person["user_account_id"], role, 1)
        for role in ("billing administrator", "validator", "reviewer")
    ])
    verified = CycleStore().store.appraiser_verification_for_account(account_id)
    assert verified and verified["verified"] is True
    assert verified.get("status") != "pending"
    assert verified["customer_account_id"] == account_id
    assert verified["license_number"] == number and verified["issuing_state"] == state
    assert verified["record_reference"] == reference
    assert start <= datetime.fromisoformat(verified["verification_date"]).date() <= end
    # The existing IT-79 solo signup path has no configured introductory offer.
    assert_no_grant(path)
