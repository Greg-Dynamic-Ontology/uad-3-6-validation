"""IT-80R1S3. A verified signup grant must never represent cash received.

Use the IT-85 signup and retry paths with synthetic approved terms. The
legacy lot payment_id holds a signup reference for complimentary credits.
"""
from contextlib import closing
import json
import sqlite3
from io import BytesIO
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from app import main
from app.services.account_cycle_validation import CycleStore


ORIGIN = "https://testserver"
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
DETAILS = {
    "display_name": "Casey Morgan",
    "phone_number": "12025550179",
    "account_display_name": "Morgan Appraisal",
    "primary_contact_name": "Casey Morgan",

}


NUMBER = "0008521"
HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}


def assert_no_payment_records(path):
    # Payment tables are created lazily. Inspect all that exist in this fresh store.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if any(word in table.lower() for word in (
                "purchase", "checkout", "payment", "capture", "deposit", "payout", "settlement"
            )):
                quoted = '"' + table.replace('"', '""') + '"'
                assert db.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0] == 0, (
                    f"IT-80R1S3: complimentary onboarding wrote a record in {table}"
                )


def ledger(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        grants = [dict(r) for r in db.execute("SELECT * FROM customer_signup_grants")]
        lots = [dict(r) for r in db.execute("SELECT * FROM cv_credit_lots")]
        events = [json.loads(r["document"]) for r in db.execute("SELECT * FROM cv_credit_history")]
    return grants, lots, events


@pytest.mark.parametrize("quantity", [3, 11])
@pytest.mark.parametrize("pathway", ["signup", "pending-retry"])
def test_it_80_r1_s3_issue_complimentary_grant_without_creating_payment(
    tmp_path, monkeypatch, pathway, quantity,
):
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
        assert cookie_password == PASSWORD
        assert session_data == "first"
        user = {"id": f"user_{session_data}", "email": f"{session_data}@example.test",
                "email_verified": True}
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(authenticated=True, user=user))

    workos = Mock()
    workos.return_value.user_management.load_sealed_session.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)
    offer = {
        "version": f"it80-synthetic-v{quantity}",
        "grant_credits": quantity,
        "eligibility": "verified_appraiser",
        "expiration": "never",
    }
    monkeypatch.setattr(main.app.state, "introductory_offer", None, raising=False)
    monkeypatch.setattr(main.app.state, "_introductory_offer_versions", {}, raising=False)
    main.configure_introductory_offer(main.app, offer)

    def lookup(license_number, issuing_state):
        assert license_number == NUMBER and issuing_state == "CO"
        return {"license_number": NUMBER, "issuing_state": issuing_state, "status": "active",
                "name": DETAILS["display_name"], "record_reference": f"urn:asc:{uuid4().hex}"}

    registry = SimpleNamespace(lookup=lookup)
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)

    def signup(client):
        client.cookies.set(main.SESSION_COOKIE_NAME, "first")
        return client.post("/account/setup", headers=HEADERS, json={"user_data": {
            **DETAILS, "account_type": "solo", "primary_contact_email": "first@example.test",
            "license_number": NUMBER, "issuing_state": "CO",
        }})

    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        provider = Mock()
        monkeypatch.setattr(main.customer_validation_entry, "_checkout_provider", provider)
        if pathway == "pending-retry":
            monkeypatch.setattr(main.app.state, "asc_registry", None)
        assert_no_payment_records(path)
        first = signup(client)
        assert first.status_code in (201, 202)
        account = first.json()["customer_account_id"]
        user = first.json()["user_account_id"]
        if pathway == "pending-retry":
            assert first.json()["verification_status"] == "pending"
            assert ledger(path) == ([], [], [])
            monkeypatch.setattr(main.app.state, "asc_registry", registry)
            retry = client.post("/account/appraiser-verification/retry", headers=HEADERS,
                                json={"customer_account_id": account})
            assert retry.status_code == 200

        result = retry if pathway == "pending-retry" else first
        assert result.json()["granted_credits"] == quantity
        evidence = cycles.store.appraiser_verification_for_account(account)
        assert evidence and evidence["verified"] is True
        assert (evidence["license_number"], evidence["issuing_state"]) == (NUMBER, "CO")
        balance = cycles.available_credits(account)
        assert balance == offer["grant_credits"], (
            f"IT-80R1S3: {pathway} verified the license but expected {quantity} introductory "
            f"credits and found {balance}"
        )
        original = ledger(path)
        grants, lots, events = original
        assert len(grants) == len(lots) == len(events) == 1
        grant, lot, event = grants[0], lots[0], events[0]
        assert grant["user_account_id"] == user
        assert grant["customer_account_id"] == lot["account_id"] == event["customer_account_id"] == account
        assert grant["lot_id"] == lot["lot_id"] == event["lot_id"]
        assert grant["granted_credits"] == lot["remaining"] == event["quantity"] == quantity
        assert lot["payment_id"] == f"signup:{user}"
        assert event["kind"] == "introductory_credits_granted"
        assert event["source"] == "signup" and event["effective_at"]
        assert event["offer_version"] == offer["version"]
        assert event["license_number"] == NUMBER and event["issuing_state"] == "CO"
        assert not provider.mock_calls
        assert event["onboarding_event"] == f"signup:{user}"
        assert event["onboarding_event"] == lot["payment_id"]
        assert event["invitation_id"] is None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute(
                "SELECT lot_id, offer_version FROM appraiser_license_grants"
            ).fetchall() == [(lot["lot_id"], offer["version"])]

    assert not provider.mock_calls, "Complimentary onboarding contacted the payment provider"
    assert_no_payment_records(path)
    assert ledger(path) == original
