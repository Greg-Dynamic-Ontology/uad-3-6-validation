"""IT-86R1S2: Require sign-in before registration.

Exercise UAD redirects and callback cookie handling with a simulated WorkOS
exchange. No live credentials, registry access or development credits required.
"""
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from workos.session import unseal_data
from lxml import html
from contextlib import closing
import sqlite3
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient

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
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.iterdump())


def test_it_86_r1_s2_require_sign_in_before_registration(tmp_path, monkeypatch):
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

    user = {"id": IDENTITY, "email": EMAIL, "email_verified": True}
    code_value = "it86-test-authorization-code"

    def authorize(*, provider, redirect_uri, state=None, **kwargs):
        assert provider == "authkit"
        assert redirect_uri == ORIGIN + "/auth/callback"
        # Simulate only the hosted provider hop. UAD must choose the return URL.
        query = {"code": code_value}
        if state is not None:
            query["state"] = state
        return redirect_uri + "?" + urlencode(query)

    def exchange(*, code, **kwargs):
        assert code == code_value
        return SimpleNamespace(
            user=SimpleNamespace(to_dict=lambda: dict(user)),
            access_token="it86-access", refresh_token="it86-refresh", impersonator=None,
        )

    def load_session(*, session_data, cookie_password):
        assert cookie_password == PASSWORD
        data = unseal_data(session_data, cookie_password)
        assert data["access_token"] == "it86-access"
        assert data["user"]["id"] == IDENTITY
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(
            authenticated=True, user=data["user"],
        ))

    workos = Mock()
    manager = workos.return_value.user_management
    manager.get_authorization_url.side_effect = authorize
    manager.authenticate_with_code.side_effect = exchange
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)

    # IT-85R1S3 creates an existing unverified owner in the disposable store.
    def setup_session(*, session_data, cookie_password):
        assert session_data == SESSION and cookie_password == PASSWORD
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(
            authenticated=True, user=dict(user),
        ))

    manager.load_sealed_session.side_effect = setup_session
    registry = SimpleNamespace(lookup=Mock(side_effect=TimeoutError("synthetic ASC timeout")))
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)
    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        client.cookies.set(main.SESSION_COOKIE_NAME, SESSION)
        signup = client.post(
            "/account/setup", headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
            json={"user_data": {**DETAILS, "account_type": "solo",
                                "license_number": "000862", "issuing_state": "CO"}},
        )
        assert signup.status_code in (201, 202), f"SETUP: signup HTTP {signup.status_code}"
        account = signup.json()["customer_account_id"]
        pending = cycles.store.appraiser_verification_for_account(account)
        assert pending and pending["status"] == "pending" and pending["verified"] is False
        assert_no_grant(path)

        # From here on the only accepted session is one sealed by the real callback.
        client.cookies.clear()
        manager.reset_mock()
        manager.load_sealed_session.side_effect = load_session
        registry.lookup.reset_mock()
        before = snapshot(path)
        route = "/account/appraiser-registration"
        response = client.get(route, params={"customer_account_id": account})
        assert snapshot(path) == before, "Anonymous access changed customer records"
        assert main.SESSION_COOKIE_NAME not in client.cookies
        assert DETAILS["display_name"] not in response.text
        assert "000862" not in response.text
        assert response.status_code in (302, 303, 307, 308), (
            "IT-86R1S2: signed-out visitors must be redirected to sign in. "
            f"Received HTTP {response.status_code}."
        )

        # Follow only redirects emitted by UAD, with no fallback navigation.
        callbacks = 0
        for _ in range(6):
            if not response.is_redirect:
                break
            target = urljoin(str(response.url), response.headers["location"])
            parsed = urlsplit(target)
            assert (parsed.scheme, parsed.netloc) == ("https", "testserver"), (
                "Unexpected destination outside the isolated sign-in flow"
            )
            if parsed.path == "/auth/callback":
                callbacks += 1
                manager.get_authorization_url.assert_called_once()
                manager.authenticate_with_code.assert_not_called()
                assert main.SESSION_COOKIE_NAME not in client.cookies
            response = client.get(target)
            assert snapshot(path) == before, "Sign-in or return changed customer records"
            registry.lookup.assert_not_called()
            if parsed.path == "/auth/callback":
                assert response.is_redirect
                manager.authenticate_with_code.assert_called_once()
                cookie, = [c for c in client.cookies.jar if c.name == main.SESSION_COOKIE_NAME]
                assert cookie.secure and cookie.has_nonstandard_attr("HttpOnly")
        assert callbacks == 1, "Expected exactly one UAD authentication callback"
        manager.get_authorization_url.assert_called_once()
        manager.authenticate_with_code.assert_called_once()
        final = urlsplit(str(response.url))
        assert final.path == route, "IT-86R1S2: sign-in did not return to registration"
        assert parse_qs(final.query).get("customer_account_id") == [account]
        assert response.status_code == 200
        assert response.headers["content-type"].split(";")[0] == "text/html"
        assert manager.load_sealed_session.called
        page = html.fromstring(response.content)
        assert DETAILS["display_name"] in page.text_content()
        assert page.xpath('//input[@name="license_number"]')
        assert page.xpath('//select[@name="issuing_state"]')
        registry.lookup.assert_not_called()
        assert snapshot(path) == before
        assert_no_grant(path)
        assert cycles.available_credits(account) == 0
