"""IT-80R1S2. Reject unresolved offers at issuance, even after configuration drift.

Exercise the IT-85 verified-license paths with a private temporary database.
Only external services are simulated. No commercial credit amount is assumed.
"""
from contextlib import closing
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
    "version": "it80-test-offer-v1",
    "expiration": "never",
}
HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}


def assert_no_issuance(path):
    # A rolled-back first signup may also roll back creation of the grant tables.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert {"cv_credit_lots", "cv_credit_history"} <= tables
        for table in ("customer_signup_grants", "appraiser_license_grants",
                      "cv_credit_lots", "cv_credit_history"):
            if table in tables:
                assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, (
                    f"IT-80R1S2: unresolved offer left records in {table}"
                )


@pytest.mark.parametrize("pathway", ["signup", "pending-retry"])
@pytest.mark.parametrize("partial", [
    pytest.param({"eligibility": "verified_appraiser"}, id="missing-quantity"),
    pytest.param({"eligibility": "verified_appraiser", "proposed_value_usd": 50},
                 id="dollars-without-credit-quantity"),
    pytest.param({"grant_credits": 7}, id="missing-eligibility"),
    pytest.param({"grant_credits": 7, "eligibility": "  "}, id="blank-eligibility"),
])
def test_it_80_r1_s2_refuse_issuance_when_grant_terms_are_unresolved(
    tmp_path, monkeypatch, pathway, partial,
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
    # Deliberately bypass publication to test independent issuance-time checks.
    terms = {**OFFER, **partial}
    monkeypatch.setattr(main.app.state, "introductory_offer", terms.copy(), raising=False)

    def lookup(license_number, issuing_state):
        assert license_number == NUMBER and issuing_state == "CO"
        return {"license_number": NUMBER, "issuing_state": issuing_state, "status": "active",
                "name": DETAILS["display_name"], "record_reference": f"urn:asc:{uuid4().hex}"}

    registry = SimpleNamespace(lookup=Mock(side_effect=lookup))
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)

    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        client.cookies.set(main.SESSION_COOKIE_NAME, "first")
        if pathway == "pending-retry":
            monkeypatch.setattr(main.app.state, "asc_registry", None)
        response = client.post("/account/setup", headers=HEADERS, json={"user_data": {
            **DETAILS, "account_type": "solo", "primary_contact_email": "first@example.test",
            "license_number": NUMBER, "issuing_state": "CO",
        }})
        if pathway == "pending-retry":
            assert response.status_code in (201, 202)
            assert response.json()["verification_status"] == "pending"
            account = response.json()["customer_account_id"]
            assert_no_issuance(path)
            monkeypatch.setattr(main.app.state, "asc_registry", registry)
            response = client.post(
                "/account/appraiser-verification/retry", headers=HEADERS,
                json={"customer_account_id": account},
            )

        registry.lookup.assert_called_once()
        assert response.status_code == 503, (
            f"IT-80R1S2: expected unavailable grant terms, got HTTP {response.status_code}"
        )
        assert response.json()["detail"] == "Introductory offer terms are unavailable."
        assert main.app.state.introductory_offer == terms
        assert_no_issuance(path)
