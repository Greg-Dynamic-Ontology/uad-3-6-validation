"""IT-86R3S1: Explain a registry mismatch without disclosing registry data.

Exercise all four IT-85R1S2 refusals through the registration form.
Use a disposable pending account and simulated external services.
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


@pytest.mark.parametrize("problem", ["not-found", "inactive", "different-name", "wrong-state"])
def test_it_86_r3_s1_explain_a_registry_mismatch(tmp_path, monkeypatch, playwright, problem):
    number, state = "000aB-86.31", "UT"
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
        calls = []
        reference = "urn:example:asc:private-reference-8631"
        record = {
            "license_number": number,
            "issuing_state": "WA" if problem == "wrong-state" else state,
            "name": "Jordan Whitaker" if problem == "different-name" else DETAILS["display_name"],
            "status": "inactive" if problem == "inactive" else "active",
            "record_reference": reference,
        }

        def match(license_number, issuing_state):
            calls.append((license_number, issuing_state))
            return None if problem == "not-found" else record.copy()

        def assert_unverified():
            reader = CycleStore()
            assert reader.store.path == path.resolve()
            saved = reader.store.appraiser_verification_for_account(account)
            assert saved is None or saved["verified"] is False, (
                "IT-86R3S1: an unconfirmed match must never verify the account"
            )
            assert_no_grant(path)
            assert reader.available_credits(account) == 0
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                assert not db.execute("SELECT 1 FROM appraiser_verifications").fetchone()
                assert not db.execute("SELECT 1 FROM appraiser_license_grants").fetchone()

        lookup = Mock(side_effect=match)
        monkeypatch.setattr(main.app.state, "asc_registry", SimpleNamespace(lookup=lookup))
        before = snapshot(path)
        loader.reset_mock()
        route = "/account/appraiser-registration"
        result = client.get(route, params={"customer_account_id": account})
        assert result.status_code == 200, (
            f"IT-86R3S1: signed-in unverified owner must reach GET {route}. "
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
                "IT-86R3S1: registration needs a submission form containing both fields"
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
            assert calls and all(pair == (number, state) for pair in calls)
            assert not blocked
            assert len(posts) == 1
            assert_unverified()
            response = posts[0]
            exposed = "\n".join((response.text, str(response.headers.multi_items()),
                                 page.content(), page.url)).casefold()
            for private in ("private-reference-8631", "Jordan", "Whitaker", "inactive"):
                assert private.casefold() not in exposed, (
                    "IT-86R3S1: a rejected lookup exposed private registry details"
                )
            assert response.status_code in (200, 400, 422)
            assert page.locator('input[name="confirmation"]').count() == 0
            assert page.get_by_role("button", name=re.compile(r"\bconfirm\b", re.I)).count() == 0
            assert response.headers.get("content-type", "").split(";")[0] == "text/html", (
                f"IT-86R3S1 [{problem}]: expected an HTML page explaining how to correct "
                f"the mismatch or get help. Received HTTP {response.status_code} "
                f"with {response.headers.get('content-type', 'unknown content type')}."
            )
            # Exclude normal form labels, the state list and the Check details button.
            # The account holder's own name and entered values may remain visible.
            visible = " ".join(page.locator("body").evaluate(
                """body => {
                    const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
                    const text = [];
                    while (walker.nextNode()) {
                        const node = walker.currentNode;
                        const el = node.parentElement;
                        if (!el.closest('button,input,select,label,script,style,template') &&
                            el.checkVisibility({visibilityProperty:true, opacityProperty:true})) {
                            text.push(node.textContent);
                        }
                    }
                    return text.join(' ');
                }"""
            ).split())
            assert not re.search(r"\b(?:review your ASC registry match|confirm registration)\b",
                                 visible, re.I)
            if problem == "wrong-state":
                if jurisdiction.count():
                    assert jurisdiction.input_value() in ("", state)
                assert not re.search(r"\b(?:WA|Washington)\b", visible, re.I), (
                    "IT-86R3S1: the registry's different jurisdiction must stay private"
                )
            guidance = re.search(
                r"\b(?:check|correct|review|verify|re-?enter|edit|update|change|select)\b"
                r"[^.!?]{0,150}\b(?:name|licen[cs]e|number|state|jurisdiction|details)\b",
                visible, re.I,
            )
            help_text = re.search(
                r"\b(?:contact|reach|email|call|get|request|ask for)\b[^.!?]{0,80}"
                r"\b(?:support|help|assistance|administrator)\b", visible, re.I,
            )
            assert guidance or help_text, (
                "IT-86R3S1: explain how to correct the details or get help"
            )
        finally:
            browser.close()

    assert_unverified()
