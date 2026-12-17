"""IT-86R3S2: Explain that the registry cannot be checked now.

Exercise both IT-85R1S3 outages. The new details deliberately differ from
the pending signup record. A fresh browser context must allow an explicit
retry without typing either value. IT-86R2 still requires confirmation.
External dependencies are simulated. The application and ledger are real.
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


OFFER = {
    "version": "it86-test-offer-v1",
    "grant_credits": 7,
    "eligibility": "verified_appraiser",
    "expiration": "never",
}


@pytest.mark.parametrize("outage", ["timeout", "unconfigured"])
def test_it_86_r3_s2_explain_registry_unavailability(tmp_path, monkeypatch, playwright, outage):
    number, state = "000aB-86.32", "UT"
    monkeypatch.setattr(main.app.state, "introductory_offer", OFFER.copy(), raising=False)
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
        failure = Mock(side_effect=TimeoutError("private-asc-diagnostic-8632"))
        offline = SimpleNamespace(lookup=failure) if outage == "timeout" else None
        monkeypatch.setattr(main.app.state, "asc_registry", offline)

        def assert_pending():
            reader = CycleStore()
            assert reader.store.path == path.resolve()
            saved = reader.store.appraiser_verification_for_account(account)
            assert saved and saved["status"] == "pending" and saved["verified"] is False
            assert saved["customer_account_id"] == account
            assert (saved["license_number"], saved["issuing_state"]) == (number, state), (
                "IT-86R3S2: retry must retain the latest submission, not the signup details"
            )
            assert not saved.get("verification_date") and not saved.get("record_reference")
            assert reader.available_credits(account) == 0
            assert_no_grant(path)

        before = snapshot(path)
        loader.reset_mock()
        route = "/account/appraiser-registration"
        result = client.get(route, params={"customer_account_id": account})
        assert result.status_code == 200, (
            f"IT-86R3S2: signed-in unverified owner must reach GET {route}. "
            f"Expected HTTP 200, received {result.status_code}."
        )
        assert loader.called, "Registration must authenticate the current session"
        assert result.headers["content-type"].split(";")[0].strip() == "text/html"
        assert snapshot(path) == before, "Opening registration changed durable customer data"

        failure.assert_not_called()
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
                        posts.append(reply)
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
                "IT-86R3S2: registration needs a submission form containing both fields"
            )
            assert form.evaluate("f => f.method") == "post"
            submit = form.locator('button:not([type]), button[type="submit"], input[type="submit"]')
            expect(submit).to_have_count(1)
            expect(submit).to_be_visible()
            license_box.fill(number)
            jurisdiction.select_option(value=state)
            expect(license_box).to_have_value(number)
            expect(jurisdiction).to_have_value(state)
            failure.assert_not_called()
            loader.reset_mock()
            with page.expect_response(lambda r: r.request.method == "POST") as submitted:
                submit.click()
            page.wait_for_load_state("domcontentloaded")
            fields = parse_qs(submitted.value.request.post_data or "", keep_blank_values=True)
            assert fields.get("license_number") == [number]
            assert fields.get("issuing_state") == [state]
            assert loader.called, "UAD must authenticate the lookup request"
            if outage == "timeout":
                assert failure.called
                assert all(call.args == (number, state) for call in failure.call_args_list)
            assert not blocked and len(posts) == 1
            reply = posts[0]
            assert reply.status_code in (200, 202, 303, 503)
            assert "private-asc-diagnostic-8632" not in reply.text + str(reply.headers)
            assert "private-asc-diagnostic-8632" not in page.content()
            assert page.evaluate("document.contentType") == "text/html", (
                f"IT-86R3S2 [{outage}]: expected a pending verification page with retry "
                f"guidance, received HTTP {reply.status_code} and {reply.headers.get('content-type')}"
            )
            visible = " ".join(page.locator("body").inner_text().split())
            assert re.search(r"\bpending\b", visible, re.I) and re.search(
                r"\bverif(?:ication|y|ied)\b", visible, re.I
            ), "IT-86R3S2: tell the appraiser that verification is pending"
            assert re.search(r"\b(?:retry|try again|check again|recheck)\b", visible, re.I)
            assert page.locator('input[name="confirmation"]').count() == 0
            assert_pending()

            # Discard browser form state. TestClient retains the signed-in owner.
            page.close()
            restored = Mock(return_value={
                "license_number": number, "issuing_state": state,
                "name": DETAILS["display_name"], "status": "active",
                "record_reference": "urn:example:asc:IT86R3S2",
            })
            monkeypatch.setattr(main.app.state, "asc_registry", SimpleNamespace(lookup=restored))
            loader.reset_mock()
            page = browser.new_page()
            page.route("**/*", serve)
            reopened = page.goto(str(result.url))
            assert reopened and reopened.status == 200 and loader.called
            restored.assert_not_called()
            assert_pending()

            # Either a dedicated retry or a prefilled lookup form works.
            # Never refill fields or manufacture a retry payload in the test.
            retry = page.get_by_role("button", name=re.compile(
                r"\b(?:retry|try again|check again|recheck)\b", re.I
            ))
            if not retry.count():
                expect(page.locator('input[name="license_number"]')).to_have_value(number)
                expect(page.locator('select[name="issuing_state"]')).to_have_value(state)
                retry = page.get_by_role("button", name=re.compile(r"look up|check details", re.I))
            expect(retry).to_be_visible()
            expect(retry).to_be_enabled()
            loader.reset_mock()
            with page.expect_response(lambda r: r.request.method == "POST") as retried:
                retry.click()
            page.wait_for_load_state("domcontentloaded")
            assert retried.value.status in (200, 303)
            assert loader.called, "Retry must authenticate the returning customer"
            assert restored.called
            assert all(call.args == (number, state) for call in restored.call_args_list)
            for value in (number, state, DETAILS["display_name"]):
                expect(page.get_by_text(value, exact=True).first).to_be_visible()
            expect(page.get_by_role("button", name=re.compile(r"\bconfirm\b", re.I))).to_be_visible()
            assert not blocked
        finally:
            browser.close()

    evidence = CycleStore().store.appraiser_verification_for_account(account)
    assert not evidence or evidence["verified"] is False
    assert_no_grant(path)
    assert CycleStore().available_credits(account) == 0
