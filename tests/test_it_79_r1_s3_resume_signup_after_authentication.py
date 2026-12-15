"""IT-79R1S3: Resume signup after authentication.

Exercise the public page, signup, login, callback, session cookie, setup
and landing page in one browser context. Simulate hosted WorkOS and GraphDB
availability. No introductory offer is configured, as in IT-79R1S2.
"""
from contextlib import closing
from io import BytesIO
import socket
import sqlite3
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode, urlsplit
import re
from workos.session import unseal_data

import pytest
from playwright.sync_api import expect
import uvicorn

from app import main
from app.services.account_cycle_validation import CycleStore


IDENTITY = "user_it79_verified"
EMAIL = "appraiser@example.test"
PERSON = "Casey Morgan"
LABEL = "Morgan Appraisal"
PHONE = "12025550179"
CODE = "synthetic-it79-return"


@pytest.fixture
def signup_server(tmp_path, monkeypatch):
    path = tmp_path / "onboarding.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setenv("WORKOS_CLIENT_ID", "client_test_it79")
    monkeypatch.setenv("WORKOS_API_KEY", "sk_test_it79")
    password = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    monkeypatch.setenv("WORKOS_COOKIE_PASSWORD", password)
    for name in ("workos_identity_account_links", "user_accounts", "companies",
                 "authorized_company_ids_by_workos_user"):
        monkeypatch.setattr(main.app.state, name, {})

    store = CycleStore()
    assert store.store.path == path.resolve()
    store.initialize()
    with store.store.connection() as db:
        for table in ("entry_users", "entry_accounts", "entry_memberships",
                      "cv_credit_lots", "cv_credit_history"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='customer_invitations'").fetchone():
            assert not db.execute("SELECT 1 FROM customer_invitations").fetchone()

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    def authorize(*, provider, redirect_uri, state=None, **kwargs):
        # Simulate the hosted round trip without selecting a UAD landing URL.
        assert provider == "authkit"
        assert redirect_uri == origin + "/auth/callback"
        query = {"code": CODE}
        if state is not None:
            query["state"] = state
        return redirect_uri + "?" + urlencode(query)

    def exchange(*, code, **kwargs):
        assert code == CODE
        return SimpleNamespace(
            user=SimpleNamespace(to_dict=lambda: {
                "id": IDENTITY, "email": EMAIL, "email_verified": True,
            }),
            access_token="it79-access", refresh_token="it79-refresh", impersonator=None,
        )

    def load_session(*, session_data, cookie_password):
        assert cookie_password == password
        data = unseal_data(session_data, cookie_password)
        assert data["access_token"] == "it79-access"
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(
            authenticated=True, user=data["user"],
        ))

    workos = Mock()
    manager = workos.return_value.user_management
    manager.get_authorization_url.side_effect = authorize
    manager.authenticate_with_code.side_effect = exchange
    manager.load_sealed_session.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        origin = f"http://localhost:{port}"
        monkeypatch.setenv("WORKOS_REDIRECT_URI", origin + "/auth/callback")
        server = uvicorn.Server(uvicorn.Config(
            main.app, host=host, port=port, log_level="error", ws="none",
        ))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 15
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started, "SETUP: UAD did not start"
            yield origin, path, manager
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def assert_no_grant(db):
    for table in ("cv_credit_lots", "cv_credit_history", "customer_signup_grants"):
        if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), (
                f"IT-79R1S3: unexpected introductory credit record in {table}"
            )


def test_it_79_r1_s3_resume_signup_after_authentication(signup_server, page):
    origin, path, manager = signup_server
    page.goto(origin + "/")
    page.get_by_role("link", name="Sign up", exact=True).filter(visible=True).first.click()
    with page.expect_response(lambda r: urlsplit(r.url).path == "/auth/callback") as returned:
        page.get_by_role("link", name="Continue to WorkOS").click()
    assert returned.value.status == 303
    page.wait_for_load_state("domcontentloaded")
    manager.get_authorization_url.assert_called_once()
    manager.authenticate_with_code.assert_called_once()
    cookies = page.context.cookies()
    assert any(c["name"] == main.SESSION_COOKIE_NAME and c["httpOnly"] and c["secure"]
               for c in cookies), "SETUP: callback did not establish a browser session"

    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert_no_grant(db)
        identities = db.execute("SELECT user_account_id, workos_user_id FROM entry_users").fetchall()
        assert len(identities) <= 1 and all(row[1] == IDENTITY for row in identities)
        assert not db.execute("SELECT 1 FROM entry_accounts").fetchone()

    # Navigate only via the application's own redirects. Never inject a session
    # or call the completion endpoint directly from the test.
    finish = page.get_by_role("button", name=re.compile(
        r"(?:complete|finish|create|save|submit).*(?:account|signup|sign up|setup)", re.I
    ))
    expect(finish, "IT-79R1S3: verified return must resume the account setup form").to_be_visible()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert_no_grant(db)
    page.get_by_label(re.compile(r"^(your name|display name|full name)", re.I)).fill(PERSON)
    page.get_by_label(re.compile(r"^(phone|telephone|mobile)", re.I)).fill(PHONE)
    page.get_by_label(re.compile(r"^account (display )?name", re.I)).fill(LABEL)
    page.get_by_label(re.compile(r"^(primary )?contact name", re.I)).fill(PERSON)
    email = page.get_by_label(re.compile(r"^(primary )?contact email", re.I))
    if email.is_editable():
        email.fill(EMAIL)
    expect(email).to_have_value(EMAIL)

    with page.expect_response(lambda r: r.url == origin + "/account/setup"
                              and r.request.method == "POST") as completed:
        finish.click()
    assert completed.value.status == 201
    result = completed.value.json()
    panel = page.locator("#authenticated-account-entry")
    expect(panel).to_be_visible()
    expect(panel.locator("#authenticated-user")).to_contain_text(PERSON)
    expect(panel.locator("#customer-validation-accounts")).to_contain_text(LABEL)
    expect(page.locator("#demo-mode-disclosure")).not_to_be_visible()
    manager.authenticate_with_code.assert_called_once()
    assert manager.load_sealed_session.called

    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        user_id = result["user_account_id"]
        account_id = result["customer_account_id"]
        if identities:
            assert identities == [(user_id, IDENTITY)]
        assert db.execute(
            "SELECT user_account_id, workos_user_id, display_name, internal_phone_number "
            "FROM entry_users"
        ).fetchall() == [(user_id, IDENTITY, PERSON, PHONE)]
        assert db.execute(
            "SELECT customer_account_id, label, active FROM entry_accounts"
        ).fetchall() == [(account_id, LABEL, 1)]
        assert db.execute(
            "SELECT customer_account_id, user_account_id, active FROM entry_memberships "
            "WHERE role='owner'"
        ).fetchall() == [(account_id, user_id, 1)]
        assert_no_grant(db)
