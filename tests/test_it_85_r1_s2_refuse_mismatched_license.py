"""IT-85R1S2: Refuse verification when the license does not match."""
from contextlib import closing
from inspect import signature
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


@pytest.mark.parametrize("problem", ["not-found", "inactive", "different-name", "wrong-state"])
def test_it_85_r1_s2_refuse_mismatched_license(tmp_path, monkeypatch, problem):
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

    number = "000852"
    reference = f"urn:example:asc:{uuid4().hex}"
    record = {
        "license_number": number,
        "issuing_state": "UT" if problem == "wrong-state" else "CO",
        "name": "Jordan Whitaker" if problem == "different-name" else DETAILS["display_name"],
        "status": "inactive" if problem == "inactive" else "active",
        "record_reference": reference,
    }

    def lookup(license_number, issuing_state):
        # A returned record can disagree with the query. UAD must check it.
        return None if problem == "not-found" else dict(record)

    registry = SimpleNamespace(lookup=Mock(side_effect=lookup))
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        client.cookies.set(main.SESSION_COOKIE_NAME, SESSION)
        response = client.post(
            "/account/setup",
            headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
            json={"user_data": {**DETAILS, "account_type": "solo",
                                "license_number": number, "issuing_state": "CO"}},
        )
        assert loader.called, "IT-85R1S2: signup must authenticate the applicant"
        assert registry.lookup.called, "IT-85R1S2: signup skipped the registry"
        for call in registry.lookup.call_args_list:
            assert signature(lookup).bind(*call.args, **call.kwargs).arguments == {
                "license_number": number, "issuing_state": "CO",
            }

    # The store is disposable and initially empty. Check all accounts, even
    # when an error response omits the account ID or a grant was later reversed.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("appraiser_verifications", "cv_credit_lots", "cv_credit_history"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, (
                f"IT-85R1S2: {problem} produced a record in {table}"
            )
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_signup_grants'"
        ).fetchone():
            assert not db.execute("SELECT 1 FROM customer_signup_grants").fetchone()

    assert response.status_code == 422, f"IT-85R1S2: {problem} returned HTTP {response.status_code}"
    # Use the same public correction message for all four outcomes.
    assert response.json() == {"detail": "Check your name, license number and issuing state."}
    headers = str(response.headers).casefold()
    for private in (reference, "Jordan", "Whitaker", "inactive"):
        assert private.casefold() not in headers, "IT-85R1S2: registry detail in response headers"
