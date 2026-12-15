"""IT-85R2S1: Issue the introductory grant once per verified license.

IT-80, IS-5, ADR-0025. Proposed server-side contract: app.state.introductory_offer
and license/offer provenance on the existing signup grant history event.
All terms are synthetic. Only the temporary store is used.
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
OFFER = {
    "version": "it85-test-offer-v1",
    "grant_credits": 7,
    "eligibility": "verified_appraiser",
    "expiration": "never",
}
HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}


def ledger(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        grants = [dict(r) for r in db.execute("SELECT * FROM customer_signup_grants")]
        lots = [dict(r) for r in db.execute("SELECT * FROM cv_credit_lots")]
        events = [json.loads(r["document"]) for r in db.execute("SELECT * FROM cv_credit_history")]
    return grants, lots, events


@pytest.mark.parametrize("pathway", ["signup", "pending-retry"])
def test_it_85_r2_s1_issue_introductory_grant_once_per_verified_license(
    tmp_path, monkeypatch, pathway,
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
        assert session_data in {"first", "later", "control"}
        user = {"id": f"user_{session_data}", "email": f"{session_data}@example.test",
                "email_verified": True}
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(authenticated=True, user=user))

    workos = Mock()
    workos.return_value.user_management.load_sealed_session.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)
    monkeypatch.setattr(main.app.state, "introductory_offer", OFFER.copy(), raising=False)

    def lookup(license_number, issuing_state):
        assert license_number == NUMBER and issuing_state in {"CO", "UT"}
        return {"license_number": NUMBER, "issuing_state": issuing_state, "status": "active",
                "name": DETAILS["display_name"], "record_reference": f"urn:asc:{uuid4().hex}"}

    registry = SimpleNamespace(lookup=lookup)
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)

    def signup(client, who, state="CO"):
        client.cookies.clear()
        client.cookies.set(main.SESSION_COOKIE_NAME, who)
        return client.post("/account/setup", headers=HEADERS, json={"user_data": {
            **DETAILS, "account_type": "solo", "account_display_name": f"{who} Appraisal",
            "primary_contact_email": f"{who}@example.test",
            "phone_number": {"first": "12025550171", "later": "12025550172",
                             "control": "12025550173"}[who],
            "license_number": NUMBER, "issuing_state": state,
        }})

    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        provider = Mock()
        monkeypatch.setattr(main.customer_validation_entry, "_checkout_provider", provider)
        if pathway == "pending-retry":
            monkeypatch.setattr(main.app.state, "asc_registry", None)
        first = signup(client, "first")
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

        evidence = cycles.store.appraiser_verification_for_account(account)
        assert evidence and evidence["verified"] is True
        assert (evidence["license_number"], evidence["issuing_state"]) == (NUMBER, "CO")
        balance = cycles.available_credits(account)
        assert balance == OFFER["grant_credits"], (
            f"IT-85R2S1: {pathway} verified the license but expected 7 introductory "
            f"credits and found {balance}"
        )
        original = ledger(path)
        grants, lots, events = original
        assert len(grants) == len(lots) == len(events) == 1
        grant, lot, event = grants[0], lots[0], events[0]
        assert grant["user_account_id"] == user
        assert grant["customer_account_id"] == lot["account_id"] == event["customer_account_id"] == account
        assert grant["lot_id"] == lot["lot_id"] == event["lot_id"]
        assert grant["granted_credits"] == lot["remaining"] == event["quantity"] == 7
        assert lot["payment_id"] == f"signup:{user}"
        assert event["kind"] == "introductory_credits_granted"
        assert event["source"] == "signup" and event["effective_at"]
        assert event["offer_version"] == OFFER["version"]
        assert event["license_number"] == NUMBER and event["issuing_state"] == "CO"
        assert not provider.mock_calls

        repeated = signup(client, "first")
        assert repeated.status_code == 200
        assert repeated.json()["customer_account_id"] == account
        assert ledger(path) == original
        assert signup(client, "later").status_code == 409
        assert ledger(path) == original

        # Isolate historical eligibility from IT-85R1S4's current ownership
        # constraint. Simulate a former license link only in this test database.
        with cycles.store.connection() as db:
            assert db.execute(
                "DELETE FROM appraiser_verifications WHERE customer_account_id=?",
                (account,),
            ).rowcount == 1
        assert ledger(path) == original
        later = signup(client, "later")
        assert later.status_code in (201, 409)
        if later.status_code == 201:
            other = later.json()["customer_account_id"]
            assert other != account and cycles.available_credits(other) == 0
        assert ledger(path) == original, "A later account received the same license benefit"
        assert cycles.available_credits(account) == 7

        # A different applicant with the same number in a different state
        # has a different license key.
        control = signup(client, "control", "UT")
        assert control.status_code == 201
        control_id = control.json()["customer_account_id"]
        assert control_id != account and cycles.available_credits(control_id) == 7
        assert sorted((e["issuing_state"], e["license_number"]) for e in ledger(path)[2]) == [
            ("CO", NUMBER), ("UT", NUMBER),
        ]
        assert not provider.mock_calls
