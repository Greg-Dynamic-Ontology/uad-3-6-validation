"""IT-86R2S1: Show a matching registry record for confirmation.

Proposed display contract: show the name as supplied by the matching ASC
record. IT-85 compares names case-insensitively. Using different capitalization
makes a page that merely echoes account data distinguishable from a review.
No confirmation is submitted. All external services are isolated.
"""
import pytest
from urllib.parse import parse_qs, urlsplit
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


@pytest.mark.parametrize("registry_name", [
    pytest.param("Casey Morgan", id="exact-name"),
    pytest.param("CASEY MORGAN", id="registry-capitalization"),
])
def test_it_86_r2_s1_show_matching_registry_record_for_confirmation(
    tmp_path, monkeypatch, playwright, registry_name
):
    number = "000aB-86.21"
    assert registry_name.casefold() == DETAILS["display_name"].casefold()
    state = "UT"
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

    setup_number, setup_state = "000853", "CO"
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
                          "license_number": setup_number, "issuing_state": setup_state},
        })
        assert loader.called
        assert queries and all(q == (setup_number, setup_state) for q in queries)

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

        assert pending["license_number"] == setup_number != number
        assert pending["issuing_state"] == setup_state != state
        reference = "urn:example:asc:IT86R2S1:" + number
        calls = []

        def match(license_number, issuing_state):
            calls.append((license_number, issuing_state))
            if (license_number, issuing_state) != (number, state):
                return None
            return {
                "license_number": number, "issuing_state": state,
                "name": registry_name, "status": "active",
                "record_reference": reference,
            }

        def assert_exact_lookup():
            assert calls, "IT-86R2S1: valid form submission did not reach the ASC lookup"
            assert all(pair == (number, state) for pair in calls), (
                f"IT-86R2S1: expected exact lookup {(number, state)!r}, got {calls!r}"
            )

        lookup = Mock(side_effect=match)
        monkeypatch.setattr(main.app.state, "asc_registry", SimpleNamespace(lookup=lookup))
        before = snapshot(path)
        loader.reset_mock()
        route = "/account/appraiser-registration"
        result = client.get(route, params={"customer_account_id": account})
        assert result.status_code == 200, (
            f"IT-86R2S1: signed-in unverified owner must reach GET {route}. "
            f"Expected HTTP 200, received {result.status_code}."
        )
        assert loader.called, "Registration must authenticate the current session"
        assert result.headers["content-type"].split(";")[0].strip() == "text/html"
        assert snapshot(path) == before, "Opening registration changed durable customer data"

        lookup.assert_not_called()
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            posts = []
            blocked = []

            def serve(intercept):
                req = intercept.request
                target = urlsplit(req.url)
                if (target.scheme, target.netloc) != ("https", "testserver"):
                    blocked.append(req.method)
                    intercept.abort()
                    return
                if req.method == "GET" and req.url == str(result.url) and not posts:
                    reply = result
                else:
                    headers = {
                        k: v for k, v in req.all_headers().items()
                        if k in {"origin", "referer", "sec-fetch-site", "content-type", "accept"}
                    }
                    reply = client.request(req.method, req.url, headers=headers,
                                           content=req.post_data_buffer)
                    if req.method == "POST":
                        posts.append(reply.status_code)
                forwarded = {key: reply.headers[key] for key in ("content-type", "location")
                             if key in reply.headers}
                intercept.fulfill(status=reply.status_code, body=reply.content, headers=forwarded)

            page.route("**/*", serve)
            page.goto(str(result.url))
            license_box = page.locator('input[name="license_number"]')
            jurisdiction = page.locator('select[name="issuing_state"]')
            expect(license_box).to_be_editable()
            expect(jurisdiction).to_be_enabled()
            form = page.locator("form").filter(has=license_box).filter(has=jurisdiction)
            assert form.count() == 1, (
                "IT-86R2S1: registration needs a submission form containing both fields"
            )
            assert form.evaluate("f => f.method") == "post"
            submit = form.locator('button:not([type]), button[type="submit"], input[type="submit"]')
            expect(submit).to_have_count(1)
            expect(submit).to_be_visible()
            license_box.fill(number)
            jurisdiction.select_option(value=state)
            expect(license_box).to_have_value(number)
            expect(jurisdiction).to_have_value(state)
            lookup.assert_not_called()
            loader.reset_mock()
            with page.expect_response(lambda r: r.request.method == "POST") as submitted:
                submit.click()
            page.wait_for_load_state("domcontentloaded")
            fields = parse_qs(submitted.value.request.post_data or "", keep_blank_values=True)
            assert fields.get("license_number") == [number]
            assert fields.get("issuing_state") == [state]
            assert loader.called, "UAD must authenticate the lookup request"
            assert_exact_lookup()
            assert submitted.value.status in (200, 303)
            assert not blocked
            assert_no_grant(path)
            confirm = page.get_by_role("button", name=re.compile(r"\bconfirm\b", re.I))
            expect(confirm).to_have_count(1)
            expect(confirm).to_be_visible()
            expect(confirm).to_be_enabled()
            assert len(posts) == 1, "Lookup must not automatically submit confirmation"
            fresh = CycleStore()
            assert fresh.store.path == path.resolve()
            evidence = fresh.store.appraiser_verification_for_account(account)
            assert evidence is None or evidence["verified"] is False, (
                "IT-86R2S1: lookup alone must not verify the appraiser"
            )
            assert fresh.available_credits(account) == 0

            # Check visible review values, not an input, hidden token or HTML source.
            for value in (number, state, "Active", registry_name):
                shown = page.get_by_text(value, exact=True).filter(visible=True)
                expect(shown.first, (
                    f"IT-86R2S1: show the matching ASC record value {value!r} "
                    "before asking the appraiser to confirm"
                )).to_be_visible()
        finally:
            browser.close()

    durable = CycleStore()
    assert durable.store.path == path.resolve()
    recorded = durable.store.appraiser_verification_for_account(account)
    assert recorded is None or recorded["verified"] is False
    assert_no_grant(path)
    assert durable.available_credits(account) == 0
