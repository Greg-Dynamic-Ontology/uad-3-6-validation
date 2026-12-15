"""IT-79R1S2: Complete self-service signup.

Exercise the existing JSON setup boundary with a verified WorkOS session.
Proposed contract: the 201 response includes a local landing_url consumed by
the client. No introductory offer is configured in this case (IT-80R1S2).
IT-79R1S3 separately covers resuming signup after the authentication callback.
"""
from contextlib import closing
from io import BytesIO
import socket
import sqlite3
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urljoin, urlsplit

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
SESSION = "it79-synthetic-session"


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

    def load_session(*, session_data, cookie_password):
        assert session_data == SESSION and cookie_password == password
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(
            authenticated=True,
            user={"id": IDENTITY, "email": EMAIL, "email_verified": True},
        ))

    workos = Mock()
    loader = workos.return_value.user_management.load_sealed_session
    loader.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        origin = f"http://{host}:{port}"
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
            yield origin, path, loader
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def test_it_79_r1_s2_complete_self_service_signup(signup_server, page):
    origin, path, loader = signup_server
    page.context.add_cookies([{"name": main.SESSION_COOKIE_NAME, "value": SESSION,
                               "url": origin + "/", "httpOnly": True}])
    response = page.request.post(origin + "/account/setup", max_redirects=0, data={
        "user_data": {
            "display_name": PERSON, "phone_number": PHONE, "account_type": "solo",
            "account_display_name": LABEL, "primary_contact_name": PERSON,
            "primary_contact_email": EMAIL,
        },
    })
    assert response.status == 201, f"IT-79R1S2: setup returned HTTP {response.status}"
    assert loader.called, "Signup must authenticate the supplied session"
    result = response.json()

    # Use an independent reader so an in-memory link or uncommitted write fails.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        users = db.execute(
            "SELECT user_account_id, workos_user_id, display_name, internal_phone_number "
            "FROM entry_users"
        ).fetchall()
        assert len(users) == 1, (
            f"IT-79R1S2: setup returned 201 but expected one durable UAD user, found {len(users)}"
        )
        user_id = users[0][0]
        assert user_id and user_id == result["user_account_id"]
        assert users == [(user_id, IDENTITY, PERSON, PHONE)]
        accounts = db.execute(
            "SELECT customer_account_id, label, active FROM entry_accounts"
        ).fetchall()
        assert len(accounts) == 1
        account_id = accounts[0][0]
        assert account_id and accounts == [(account_id, LABEL, 1)]
        assert db.execute(
            "SELECT customer_account_id, user_account_id, active FROM entry_memberships "
            "WHERE role='owner'"
        ).fetchall() == [(account_id, user_id, 1)]
        # No approved signup offer in this fixture. Never default to a grant.
        for table in ("cv_credit_lots", "cv_credit_history", "customer_signup_grants"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), table

    landing = result.get("landing_url")
    assert isinstance(landing, str) and landing.strip(), "Signup must supply an account destination"
    url = urljoin(origin + "/", landing)
    assert urlsplit(url)[:2] == urlsplit(origin)[:2]
    with page.expect_response(lambda r: r.url == origin + "/account/context") as pending:
        document = page.goto(url)
    assert document and document.status == 200
    assert pending.value.status == 200
    context = pending.value.json()
    assert context["user_account_id"] == user_id
    assert [a["customer_account_id"] for a in context["accounts"]] == [account_id]
    assert "owner" in context["accounts"][0]["roles"]
    panel = page.locator("#authenticated-account-entry")
    expect(panel).to_be_visible()
    expect(panel.locator("#authenticated-user")).to_contain_text(PERSON)
    expect(panel.locator("#customer-validation-accounts")).to_contain_text(LABEL)
    expect(page.locator("#demo-mode-disclosure")).not_to_be_visible()
