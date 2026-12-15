"""IT-85R1S4: Protect an existing verification at signup and pending retry.

Use distinct WorkOS identities with the same legal name. Both would otherwise
match the active registry record. A changed reference detects silent overwrites.
"""
from contextlib import closing
from io import BytesIO
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app import main
from app.services.account_cycle_validation import CycleStore


ORIGIN = "https://testserver"
HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
PASSWORD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
NUMBER = "000854"
STATE = "CO"
NAME = "Casey Morgan"


def verified_rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM appraiser_verifications")]


@pytest.mark.parametrize("route", ["signup", "pending-retry"])
def test_it_85_r1_s4_refuse_license_verified_by_another_account(tmp_path, monkeypatch, route):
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

    authenticated = []

    def load_session(*, session_data, cookie_password):
        assert cookie_password == PASSWORD
        assert session_data in {"first", "second"}
        authenticated.append(session_data)
        user = {"id": f"user_it85_{session_data}", "email": f"{session_data}@example.test",
                "email_verified": True}
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(authenticated=True, user=user))

    workos = Mock()
    workos.return_value.user_management.load_sealed_session.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)

    first_ref = f"urn:example:asc:{uuid4().hex}"
    next_ref = f"urn:example:asc:{uuid4().hex}"
    reference = first_ref

    def lookup(license_number, issuing_state):
        assert (license_number, issuing_state) == (NUMBER, STATE)
        return {"license_number": NUMBER, "issuing_state": STATE, "name": NAME,
                "status": "active", "record_reference": reference}

    registry = SimpleNamespace(lookup=Mock(side_effect=lookup))
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)

    def signup(client, who):
        client.cookies.clear()
        client.cookies.set(main.SESSION_COOKIE_NAME, who)
        return client.post("/account/setup", headers=HEADERS, json={"user_data": {
            "account_type": "solo", "display_name": NAME,
            "phone_number": "12025550181" if who == "first" else "12025550182",
            "account_display_name": f"{who.title()} Appraisal",
            "primary_contact_name": NAME, "primary_contact_email": f"{who}@example.test",
            "license_number": NUMBER, "issuing_state": STATE,
        }})

    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        first = signup(client, "first")
        assert first.status_code == 201
        assert authenticated and set(authenticated) == {"first"}
        assert registry.lookup.called
        owner_id = first.json()["customer_account_id"]
        before = verified_rows(path)
        assert len(before) == 1
        row = before[0]
        assert row["customer_account_id"] == owner_id
        assert (row["license_number"], row["issuing_state"]) == (NUMBER, STATE)
        assert row["record_reference"] == first_ref and row["verification_date"]
        original = cycles.store.appraiser_verification_for_account(owner_id)
        assert original["verified"] is True

        reference = next_ref
        authenticated.clear()
        registry.lookup.reset_mock()
        if route == "signup":
            result = signup(client, "second")
            expected_status = 409
        else:
            # Establish a real second account during an outage, then retry
            # as its owner when a matching registry record becomes available.
            monkeypatch.setattr(main.app.state, "asc_registry", None)
            pending = signup(client, "second")
            assert pending.status_code in (201, 202)
            second_id = pending.json()["customer_account_id"]
            assert second_id and second_id != owner_id
            assert pending.json()["user_account_id"] != first.json()["user_account_id"]
            assert pending.json()["verification_status"] == "pending"
            assert verified_rows(path) == before
            authenticated.clear()
            monkeypatch.setattr(main.app.state, "asc_registry", registry)
            result = client.post("/account/appraiser-verification/retry", headers=HEADERS,
                                 json={"customer_account_id": second_id})
            expected_status = 403

        assert authenticated and set(authenticated) == {"second"}
        assert registry.lookup.called, "The second applicant must reach the matching registry check"

    assert verified_rows(path) == before, (
        "IT-85R1S4: the second claim changed or duplicated the original verification"
    )
    store = CycleStore().store
    assert store.path == path.resolve()
    assert store.appraiser_verification_for_account(owner_id) == original
    if route == "pending-retry":
        evidence = store.appraiser_verification_for_account(second_id)
        assert evidence is None or evidence["verified"] is False
    assert result.status_code == expected_status, (
        f"IT-85R1S4: {route} returned HTTP {result.status_code} for a duplicate license"
    )
