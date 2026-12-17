"""IT-86R3S3: Explain a license already registered to another account.

Two signed-in identities share a legal name. Both match the synthetic ASC
record. The second owner must be refused at review, before confirmation.
Proposed support setting: app.state.registration_support_email. Only a
synthetic mailbox is configured here. No messages are sent.
"""
import re
from urllib.parse import parse_qs, unquote, urlsplit
from playwright.sync_api import expect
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


SUPPORT = "registration-help@example.test"


def test_it_86_r3_s3_explain_license_registered_to_another_account(tmp_path, monkeypatch, playwright):
    monkeypatch.setattr(main.app.state, "registration_support_email", SUPPORT, raising=False)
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
        # Sign up a second owner during a simulated outage, as in IT-85R1S4.
        monkeypatch.setattr(main.app.state, "asc_registry", None)
        pending = signup(client, "second")
        assert pending.status_code in (201, 202)
        account = pending.json()["customer_account_id"]
        assert account != owner_id
        assert pending.json()["user_account_id"] != first.json()["user_account_id"]
        assert pending.json()["verification_status"] == "pending"
        assert cycles.available_credits(owner_id) == 7
        assert cycles.available_credits(account) == 0
        monkeypatch.setattr(main.app.state, "asc_registry", registry)

        def ledger():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                return tuple(db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                             for table in ("cv_credit_lots", "cv_credit_history",
                                           "appraiser_license_grants", "customer_signup_grants"))

        balances = ledger()
        assert all(len(rows) == 1 for rows in balances)
        route = "/account/appraiser-registration"
        result = client.get(route, params={"customer_account_id": account})
        assert result.status_code == 200
        assert authenticated and set(authenticated) == {"second"}
        registry.lookup.assert_not_called()
        number, state = NUMBER, STATE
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
                "IT-86R3S3: registration needs a submission form containing both fields"
            )
            assert form.evaluate("f => f.method") == "post"
            submit = form.locator('button:not([type]), button[type="submit"], input[type="submit"]')
            expect(submit).to_have_count(1)
            expect(submit).to_be_visible()
            license_box.fill(number)
            jurisdiction.select_option(value=state)
            expect(license_box).to_have_value(number)
            expect(jurisdiction).to_have_value(state)
            registry.lookup.assert_not_called()
            authenticated.clear()
            with page.expect_response(lambda r: r.request.method == "POST") as submitted:
                submit.click()
            page.wait_for_load_state("domcontentloaded")
            fields = parse_qs(submitted.value.request.post_data or "", keep_blank_values=True)
            assert fields.get("license_number") == [number]
            assert fields.get("issuing_state") == [state]
            assert authenticated and set(authenticated) == {"second"}
            assert len(posts) == 1 and not blocked
            reply = posts[0]
            reader = CycleStore()
            assert reader.store.path == path.resolve()
            assert verified_rows(path) == before
            assert reader.store.appraiser_verification_for_account(owner_id) == original
            second = reader.store.appraiser_verification_for_account(account)
            assert second is None or second["verified"] is False
            assert ledger() == balances

            # Check headers, source, hidden markup, URL and visible content.
            exposed = unquote("\n".join((reply.text, str(reply.headers.multi_items()),
                                        page.content(), page.url))).casefold()
            for private in (owner_id, first.json()["user_account_id"], "user_it85_first",
                            "first@example.test", "First Appraisal", "12025550181", first_ref):
                if private.casefold() in exposed:
                    raise AssertionError("IT-86R3S3: the refusal disclosed first-account data")

            assert reply.status_code in (200, 403, 409, 422)
            assert page.evaluate("document.contentType") == "text/html"
            text = " ".join(page.locator("body").inner_text().split())
            assert re.search(r"\blicen[cs]e\b", text, re.I) and re.search(
                r"\b(?:cannot|can['’]t|unable to|could not|couldn['’]t|not available|"
                r"not eligible|not permitted|already registered)\b", text, re.I
            ) and re.search(r"\bregist\w*\b", text, re.I) and re.search(
                r"\b(?:this|your) account\b", text, re.I
            ), "IT-86R3S3: explain that this license cannot be registered to this account"
            assert page.locator('input[name="confirmation"]').count() == 0
            assert page.get_by_role("button", name=re.compile(r"\bconfirm\b", re.I)).count() == 0
            contact = page.locator(f'a[href="mailto:{SUPPORT}"]:visible')
            assert SUPPORT in text or contact.count() > 0, (
                "IT-86R3S3: provide the configured support address or a visible email link"
            )
        finally:
            browser.close()

    assert verified_rows(path) == before
    assert ledger() == balances
    assert CycleStore().available_credits(account) == 0
