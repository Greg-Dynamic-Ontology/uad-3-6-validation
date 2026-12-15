"""IT-79R2S4: Activate an invitation under the intended verified identity.

Exercises the customer browser path, complementing IT-73R3S2 and IS-5.
Only hosted authentication and GraphDB availability are simulated. Use a
synthetic approved offer and the existing individual account fields from
IT-79R1S3. No real invitations are mailed.
"""
from datetime import datetime, timedelta, timezone
import json
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations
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
def invitation_server(tmp_path, monkeypatch):
    monkeypatch.setenv("UAD_ACTIVATION_MAX_FAILURES", "3")
    monkeypatch.setenv("UAD_ACTIVATION_WINDOW_SECONDS", "60")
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


def test_it_79_r2_s4_activate_an_invitation_under_the_intended_verified_identity(
    invitation_server, page,
):
    origin, path, manager = invitation_server
    store = CustomerValidationStore(path=path)
    issued = invitations.issue_customer_invitation(
        store, recipient_email=EMAIL, recipient_name=PERSON, issued_by="authorized-admin",
        terms=invitations.CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)),
        now=datetime.now(timezone.utc),
    )
    mailbox = Mock(spec=invitations.OutboundMailSender)
    invitations.send_customer_invitation_email(
        issued, sender=mailbox, onboarding_base_url=origin,
    )
    mailbox.send.assert_called_once()
    body = mailbox.send.call_args.args[0].body
    link = re.search(re.escape(origin) + r"/invitations/onboard\?invitation=[\w-]+", body)
    assert link and link.group().endswith("=" + issued.invitation_id)
    code = issued.activation_code
    if not code or code not in body:
        pytest.fail("SETUP: no matching code in the simulated invitation")

    urls = []
    page.on("request", lambda request: urls.append(request.url))
    response = page.goto(link.group())
    assert response and response.status == 200
    with page.expect_response(lambda r: urlsplit(r.url).path == "/auth/callback") as callback:
        page.get_by_role("link", name=re.compile("sign in", re.I)).click()
    assert callback.value.status == 303
    page.wait_for_load_state("domcontentloaded")
    manager.authenticate_with_code.assert_called_once()
    assert any(c["name"] == main.SESSION_COOKIE_NAME and c["httpOnly"] and c["secure"]
               for c in page.context.cookies()), "SETUP: missing authenticated browser session"

    # Opening the link and authenticating are not consent to activate.
    saved = invitations.find_customer_invitation(store, issued.invitation_id)
    assert saved.status == "pending" and saved.activated_by is None
    assert store.user_for_identity(IDENTITY) is None
    with store.connection() as db:
        for table in ("entry_accounts", "entry_memberships", "customer_invitation_activations",
                      "cv_credit_lots", "cv_credit_history"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()

    activation = page.get_by_label(re.compile(r"activation code", re.I))
    expect(activation, "IT-79R2S4: verified recipient must be able to enter the invitation activation code").to_be_visible()
    activation.fill(code)
    page.get_by_label(re.compile(r"^(your name|display name|full name)", re.I)).fill(PERSON)
    page.get_by_label(re.compile(r"^(phone|telephone|mobile)", re.I)).fill(PHONE)
    page.get_by_label(re.compile(r"^account (display )?name", re.I)).fill(LABEL)
    page.get_by_label(re.compile(r"^(primary )?contact name", re.I)).fill(PERSON)
    email = page.get_by_label(re.compile(r"^(primary )?contact email", re.I))
    if email.is_editable():
        email.fill(EMAIL)
    expect(email).to_have_value(EMAIL)
    assert invitations.find_customer_invitation(store, issued.invitation_id).status == "pending"
    page.get_by_role("button", name=re.compile(r"activate|accept invitation", re.I)).click()

    panel = page.locator("#authenticated-account-entry")
    expect(panel).to_be_visible()
    expect(panel.locator("#authenticated-user")).to_contain_text(PERSON)
    expect(panel.locator("#customer-validation-accounts")).to_contain_text(LABEL)
    expect(page.locator("#demo-mode-disclosure")).not_to_be_visible()
    if any(code in url for url in urls):
        pytest.fail("IT-79R2S4: activation code exposed in a request URL")
    manager.authenticate_with_code.assert_called_once()
    assert manager.load_sealed_session.called

    reader = CustomerValidationStore(path=path)
    user = reader.user_for_identity(IDENTITY)
    assert user and user["display_name"] == PERSON
    user_id = user["user_account_id"]
    accounts = reader.accounts_for_user(user_id)
    assert len(accounts) == 1 and accounts[0]["label"] == LABEL
    assert "owner" in accounts[0]["roles"]
    account_id = accounts[0]["customer_account_id"]
    saved = invitations.find_customer_invitation(reader, issued.invitation_id)
    assert saved.status == "activated" and saved.activated_by == user_id
    assert saved.recipient_email == EMAIL and saved.activation_code is None
    assert CycleStore(reader).available_credits(account_id) == 7
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute(
            "SELECT invitation_id, user_account_id, customer_account_id, granted_credits "
            "FROM customer_invitation_activations"
        ).fetchall() == [(issued.invitation_id, user_id, account_id, 7)]
        assert db.execute("SELECT COUNT(*) FROM customer_signup_grants").fetchone()[0] == 0
        events = [json.loads(row[0]) for row in db.execute("SELECT document FROM cv_credit_history")]
        assert len(events) == 1
        grant = events[0]
        assert grant["kind"] == "introductory_credits_granted"
        assert grant["source"] == "invitation" and grant["invitation_id"] == issued.invitation_id
        assert grant["customer_account_id"] == account_id and grant["quantity"] == 7
        assert db.execute("SELECT lot_id, account_id, remaining FROM cv_credit_lots").fetchall() == [
            (grant["lot_id"], account_id, 7)
        ]
