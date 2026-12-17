"""IT-86R4S1: Show a verified appraiser the recorded registration."""
from datetime import date
import re
from contextlib import closing
from io import BytesIO
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient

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


def test_it_86_r4_s1_show_recorded_registration_to_verified_appraiser(
    tmp_path, monkeypatch, playwright
):
    monkeypatch.setattr(main.app.state, "introductory_offer", {
        "version": "it86-test-offer-v1", "grant_credits": 7,
        "eligibility": "verified_appraiser", "expiration": "never",
    }, raising=False)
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
        assert session_data == "first"
        authenticated.append(session_data)
        user = {"id": f"user_it85_{session_data}", "email": f"{session_data}@example.test",
                "email_verified": True}
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(authenticated=True, user=user))

    workos = Mock()
    workos.return_value.user_management.load_sealed_session.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)

    first_ref = f"urn:example:asc:{uuid4().hex}"

    def lookup(license_number, issuing_state):
        assert (license_number, issuing_state) == (NUMBER, STATE)
        return {"license_number": NUMBER, "issuing_state": STATE, "name": NAME,
                "status": "active", "record_reference": first_ref}

    registry = SimpleNamespace(lookup=Mock(side_effect=lookup))
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)

    def signup(client, who):
        client.cookies.clear()
        client.cookies.set(main.SESSION_COOKIE_NAME, who)
        return client.post("/account/setup", headers=HEADERS, json={"user_data": {
            "account_type": "solo", "display_name": NAME,
            "phone_number": "12025550181",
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

        # A historical fixture distinguishes the recorded date from today's date.
        recorded = date(2024, 2, 29)
        with closing(sqlite3.connect(path)) as db, db:
            assert db.execute(
                "UPDATE appraiser_verifications SET verification_date=? "
                "WHERE customer_account_id=?", (recorded.isoformat(), owner_id)
            ).rowcount == 1
        saved = verified_rows(path)
        assert saved[0]["verification_date"] == recorded.isoformat()
        assert cycles.store.appraiser_verification_for_account(owner_id)["verified"] is True
        assert cycles.available_credits(owner_id) == 7

        authenticated.clear()
        registry.lookup.reset_mock()
        registry.lookup.side_effect = AssertionError("Viewing a registration must not reverify it")
        response = client.get(
            "/account/appraiser-registration", params={"customer_account_id": owner_id}
        )
        assert response.status_code == 200, (
            "IT-86R4S1: the verified owner must be able to view the recorded "
            f"registration, received HTTP {response.status_code}"
        )
        assert authenticated and set(authenticated) == {"first"}
        registry.lookup.assert_not_called()
        assert response.headers["content-type"].startswith("text/html")
        assert verified_rows(path) == saved
        assert cycles.available_credits(owner_id) == 7

        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content(response.text)
            visible = " ".join(page.locator("body").inner_text().split())
            assert re.search(rf"(?<!\w){re.escape(NUMBER)}(?!\w)", visible), "Missing exact license"
            assert re.search(r"\b(?:CO|Colorado)\b", visible), "Missing issuing state"
            assert re.search(
                r"\b(?:2024-02-29|0?2[/-]29[/-]2024|Feb(?:ruary)?\.? 29,? 2024|"
                r"29 Feb(?:ruary)? 2024)\b", visible
            ), "Missing recorded verification date"
            assert page.locator(
                'input[name="license_number"], input[name="issuing_state"], '
                'select[name="issuing_state"], form[action*="appraiser-registration"]'
            ).count() == 0, "Verified owners must not receive the registration entry form"
            assert page.get_by_role(
                "button", name=re.compile(r"look ?up|check license|register license|confirm registration", re.I)
            ).count() == 0, "Registration actions are still offered"
        finally:
            browser.close()
