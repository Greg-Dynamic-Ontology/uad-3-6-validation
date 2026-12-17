"""IT-86R1S3: Check entered details before looking them up.

Proposed UI contract: a same-origin POST form returns the registration page
with visible correction guidance. Accept HTTP 200, 400 or 422 for that page.
Use a disposable pending owner and simulated external services as in IT-86R1S1.
"""
import pytest
from urllib.parse import urlsplit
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


@pytest.mark.parametrize(
    "number, state, field, guidance",
    [
        pytest.param("", "CO", r"licen[cs]e", r"enter|provide|required|missing|blank",
                     id="no-license-number"),
        pytest.param("00086A", "", r"state|jurisdiction", r"choose|select|required|missing|provide",
                     id="no-issuing-state"),
        pytest.param("00@86!", "UT", r"licen[cs]e",
                     r"character|invalid|format|letter|digit|allowed|remove|contain",
                     id="invalid-license-characters"),
    ],
)
def test_it_86_r1_s3_check_entered_details_before_lookup(
    tmp_path, monkeypatch, playwright, number, state, field, guidance
):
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

        lookup = Mock(side_effect=AssertionError("Invalid registration must not query ASC"))
        monkeypatch.setattr(main.app.state, "asc_registry", SimpleNamespace(lookup=lookup))
        before = snapshot(path)
        loader.reset_mock()
        route = "/account/appraiser-registration"
        result = client.get(route, params={"customer_account_id": account})
        assert result.status_code == 200, (
            f"IT-86R1S3: signed-in unverified owner must reach GET {route}. "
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
                intercept.fulfill(status=reply.status_code, body=reply.content,
                                  content_type=reply.headers.get("content-type", "text/plain"))

            page.route("**/*", serve)
            page.goto(str(result.url))
            license_box = page.locator('input[name="license_number"]')
            jurisdiction = page.locator('select[name="issuing_state"]')
            expect(license_box).to_be_editable()
            expect(jurisdiction).to_be_enabled()
            form = page.locator("form").filter(has=license_box).filter(has=jurisdiction)
            assert form.count() == 1, (
                "IT-86R1S3: registration needs a submission form containing both fields"
            )
            assert form.evaluate("f => f.method") == "post"
            submit = form.locator('button:not([type]), button[type="submit"], input[type="submit"]')
            expect(submit).to_have_count(1)
            expect(submit).to_be_visible()
            license_box.fill(number)
            if state:
                jurisdiction.select_option(value=state)
            expect(license_box).to_have_value(number)
            expect(jurisdiction).to_have_value(state)
            # Prove server validation even when HTML required/pattern checks are absent.
            form.evaluate("f => { f.noValidate = true; }")
            loader.reset_mock()
            with page.expect_response(lambda r: r.request.method == "POST", timeout=10000) as sent:
                submit.click()
            page.wait_for_load_state("domcontentloaded")
            assert sent.value.status in (200, 400, 422)
            assert posts == [sent.value.status]
            assert loader.called, "The submission must authenticate the signed-in user"
            lookup.assert_not_called()
            assert not blocked, "The registration page attempted an external request"
            assert snapshot(path) == before, "Invalid input changed durable customer data"

            error = page.locator('[role="alert"]:visible, [aria-live="assertive"]:visible')
            expect(error.first, "Explain the correction on the registration page").to_be_visible()
            messages = error.all_inner_texts()
            assert any(re.search(field, msg, re.I) and re.search(guidance, msg, re.I)
                       for msg in messages), (
                "IT-86R1S3: identify the incorrect field and explain how to correct it"
            )
            expect(license_box).to_be_editable()
            expect(license_box).to_have_value(number)
            expect(jurisdiction).to_be_enabled()
            expect(jurisdiction).to_have_value(state)
            expect(submit).to_be_visible()
        finally:
            browser.close()

        lookup.assert_not_called()
        assert snapshot(path) == before
        assert_no_grant(path)
        assert CycleStore().available_credits(account) == 0
