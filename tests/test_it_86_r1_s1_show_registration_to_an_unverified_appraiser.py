"""IT-86R1S1: Show the registration page to an unverified appraiser.

Proposed GET /account/appraiser-registration?customer_account_id=...
Use the owner's personal display name, the name IT-85 checks against ASC.
The setup reproduces IT-85R1S3. Only the external dependencies are substituted.
"""
import re
from contextlib import closing
import sqlite3
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
from playwright.sync_api import expect

from app import main
from app.services.account_cycle_validation import CycleStore


ORIGIN = "https://testserver"
IDENTITY = "user_it86_license"
EMAIL = "license@example.test"
SESSION = "synthetic-it86-license"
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


def snapshot(path):
    """Compare all persisted customer rows, including any new registration tables."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.iterdump())


def test_it_86_r1_s1_show_registration_to_an_unverified_appraiser(tmp_path, monkeypatch, playwright):
    path = tmp_path / "license.sqlite3"
    for key, value in {
        "UAD_CUSTOMER_STORE": str(path),
        "UAD_DEPLOYMENT_ENVIRONMENT": "test",
        "UAD_ACTIVATION_MAX_FAILURES": "3",
        "UAD_ACTIVATION_WINDOW_SECONDS": "60",
        "WORKOS_CLIENT_ID": "client_test_it86",
        "WORKOS_API_KEY": "sk_test_it86",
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

    registry = SimpleNamespace(lookup=unavailable)
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        client.cookies.set(main.SESSION_COOKIE_NAME, SESSION)
        response = client.post("/account/setup", headers=headers, json={
            "user_data": {**DETAILS, "account_type": "solo",
                          "license_number": number, "issuing_state": state},
        })
        assert loader.called
        assert queries and all(q == (number, state) for q in queries)

        assert response.status_code in (201, 202)
        account = response.json()["customer_account_id"]
        person = cycles.store.user_for_identity(IDENTITY)
        assert person and person["display_name"] == DETAILS["display_name"]
        owned, = cycles.store.accounts_for_user(person["user_account_id"])
        assert owned["customer_account_id"] == account and "owner" in owned["roles"]
        pending = cycles.store.appraiser_verification_for_account(account)
        assert pending and pending["verified"] is False and pending["status"] == "pending"
        assert_no_grant(path)
        assert cycles.available_credits(account) == 0

        lookup = Mock(side_effect=AssertionError("Opening registration must not query ASC"))
        monkeypatch.setattr(main.app.state, "asc_registry", SimpleNamespace(lookup=lookup))
        before = snapshot(path)
        loader.reset_mock()
        route = "/account/appraiser-registration"
        result = client.get(route, params={"customer_account_id": account})
        assert result.status_code == 200, (
            f"IT-86R1S1: signed-in unverified owner must reach GET {route}. "
            f"Expected HTTP 200, received {result.status_code}."
        )
        assert loader.called, "Registration must authenticate the current session"
        assert result.headers["content-type"].split(";")[0].strip() == "text/html"
        assert snapshot(path) == before, "Opening registration changed durable customer data"

        # Render the actual response. Forward same-origin assets and requests to
        # the same TestClient so page-load side effects are observable as well.
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            writes = []

            def serve(request_route):
                request = request_route.request
                if not request.url.startswith(ORIGIN + "/"):
                    request_route.abort()
                    return
                if request.method not in {"GET", "HEAD"}:
                    writes.append(request.method)
                    request_route.abort()
                    return
                reply = result if request.url == str(result.url) else client.request(
                    request.method, request.url
                )
                request_route.fulfill(status=reply.status_code, body=reply.content,
                                      content_type=reply.headers.get("content-type", "text/plain"))

            page.route("**/*", serve)
            page.goto(str(result.url))
            expect(page.locator("body")).to_contain_text(person["display_name"])
            license_box = page.get_by_label(re.compile(r"licen[cs]e.*(?:number|no\b|#)", re.I))
            expect(license_box).to_be_visible()
            expect(license_box).to_be_editable()
            states = page.get_by_role("combobox", name=re.compile("state|jurisdiction", re.I))
            expect(states).to_be_visible()
            expect(states).to_be_enabled()
            assert states.evaluate("e => e.tagName") == "SELECT"
            codes = states.locator("option:enabled").evaluate_all(
                "options => options.map(o => o.value.trim().toUpperCase()).filter(Boolean)"
            )
            required = set(("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD "
                            "MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC "
                            "SD TN TX UT VT VA WA WV WI WY DC").split())
            assert required <= set(codes), f"Missing jurisdictions: {sorted(required - set(codes))}"
            assert len(codes) == len(set(codes))
            assert set(codes) <= required | {"AS", "GU", "MP", "PR", "VI"}
            assert not writes, f"Registration initiated unexpected writes: {writes}"
        finally:
            browser.close()

        lookup.assert_not_called()
        assert snapshot(path) == before, "Viewing registration must leave the store unchanged"
        assert_no_grant(path)
        assert CycleStore().available_credits(account) == 0
