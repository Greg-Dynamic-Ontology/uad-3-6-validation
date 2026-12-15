"""IT-85R1S1: Verify an appraiser at signup (ADR-0025, ADR-0026).

Proposed contract: solo signup accepts license_number and issuing_state.
app.state.asc_registry.lookup returns a registry record or None.
A fresh customer store reads verification evidence by customer account ID.
No live registry, grant policy or physical storage layout is assumed.
"""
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
IDENTITY = "user_it79_license"
EMAIL = "license@example.test"
SESSION = "synthetic-it79-license"
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
DETAILS = {
    "display_name": "Casey Morgan",
    "phone_number": "12025550179",
    "account_display_name": "Morgan Appraisal",
    "primary_contact_name": "Casey Morgan",
    "primary_contact_email": EMAIL,
}


def test_it_85_r1_s1_verify_an_appraiser_at_signup(tmp_path, monkeypatch):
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
    # A number-only search could select the wrong record even with a matching name.
    number = "000851"
    reference = f"urn:example:asc:CO:{uuid4().hex}"
    records = [
        {"license_number": number, "issuing_state": state, "status": "active",
         "name": DETAILS["display_name"], "record_reference": ref}
        for state, ref in (("UT", "urn:example:asc:UT:other"), ("CO", reference))
    ]

    def lookup(license_number, issuing_state):
        return next((dict(row) for row in records
                     if row["license_number"] == license_number
                     and row["issuing_state"] == issuing_state), None)

    registry = SimpleNamespace(lookup=Mock(side_effect=lookup))
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        client.cookies.set(main.SESSION_COOKIE_NAME, SESSION)
        earliest = datetime.now(timezone.utc).date()
        response = client.post(
            "/account/setup",
            headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
            json={"user_data": {**DETAILS, "account_type": "solo",
                                "license_number": number, "issuing_state": "CO"}},
        )
        latest = datetime.now(timezone.utc).date()
        assert loader.called, "Signup must authenticate the WorkOS session"
        assert response.status_code == 201, (
            f"IT-85R1S1: licensed signup returned HTTP {response.status_code}"
        )
        result = response.json()
        assert registry.lookup.called, (
            "IT-85R1S1: signup completed without consulting the ASC registry"
        )
        from inspect import signature
        queries = [signature(lookup).bind(*call.args, **call.kwargs).arguments
                   for call in registry.lookup.call_args_list]
        assert all(q == {"license_number": number, "issuing_state": "CO"} for q in queries)

    # Read committed evidence independently of the response and registry.
    registry.lookup.side_effect = AssertionError("Reading evidence must not reverify")
    store = CycleStore().store
    assert store.path == path.resolve()
    person = store.user_for_identity(IDENTITY)
    assert person and person["user_account_id"] == result["user_account_id"]
    assert person["display_name"] == DETAILS["display_name"]
    account_id = result["customer_account_id"]
    accounts = store.accounts_for_user(person["user_account_id"])
    assert [a["customer_account_id"] for a in accounts] == [account_id]
    assert "owner" in accounts[0]["roles"]
    evidence = store.appraiser_verification_for_account(account_id)
    assert evidence, "IT-85R1S1: no durable appraiser verification"
    assert evidence["customer_account_id"] == account_id
    assert evidence["verified"] is True
    assert evidence["license_number"] == number
    assert evidence["issuing_state"] == "CO"
    assert earliest <= datetime.fromisoformat(evidence["verification_date"]).date() <= latest
    assert evidence["record_reference"] == reference
    assert store.appraiser_verification_for_account("customer-" + uuid4().hex) is None
