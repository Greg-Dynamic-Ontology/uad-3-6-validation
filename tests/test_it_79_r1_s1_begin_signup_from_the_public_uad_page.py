"""IT-79R1S1. Public signup discovery and read-only onboarding.

Carries forward IT-74R1S1/S2. The existing /login AuthKit entry serves
both new and returning identities. No callback, account or grant is needed.
"""
from io import BytesIO
from pathlib import Path
import re
import socket
from threading import Thread
from time import monotonic, sleep
from urllib.parse import parse_qs, urljoin, urlsplit

import pytest
from playwright.sync_api import expect
import uvicorn

from app import main
from app.services.account_cycle_validation import CycleStore


@pytest.fixture
def public_uad(tmp_path, monkeypatch):
    path = tmp_path / "signup.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setenv("WORKOS_CLIENT_ID", "client_test_it79")
    monkeypatch.setenv("WORKOS_API_KEY", "sk_test_it79")
    monkeypatch.setenv("WORKOS_COOKIE_PASSWORD", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    for name in ("workos_identity_account_links", "user_accounts", "companies",
                 "authorized_company_ids_by_workos_user"):
        monkeypatch.setattr(main.app.state, name, {})

    store = CycleStore()
    assert store.store.path == Path(path).resolve()
    store.initialize()

    def available(*args, **kwargs):
        result = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        result.status = 200
        return result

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
            assert server.started, "SETUP: isolated UAD server did not start"
            yield origin, store
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive(), "SETUP: UAD server failed to stop"


def assert_no_onboarding(store):
    state = main.app.state
    assert not state.user_accounts
    assert not state.companies
    assert not state.workos_identity_account_links
    assert not state.authorized_company_ids_by_workos_user
    with store.store.connection() as db:
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        required = {"entry_users", "entry_accounts", "entry_memberships",
                    "cv_credit_lots", "cv_credit_history"}
        assert required <= tables
        optional = {"customer_signup_grants", "customer_invitation_activations"}
        for table in sorted(required | (optional & tables)):
            assert db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 0, (
                f"IT-79R1S1: viewing signup wrote to {table}"
            )


def test_it_79_r1_s1_begin_signup_from_the_public_uad_page(public_uad, page):
    origin, store = public_uad
    assert_no_onboarding(store)
    response = page.goto(origin + "/")
    assert response is not None and response.status == 200
    assert_no_onboarding(store)

    signup_name = re.compile(
        r"\b(sign[\s-]*up|register|create (?:an? |your )?(?:UAD |customer )*account)\b", re.I
    )
    signup = page.get_by_role("link", name=signup_name).or_(
        page.get_by_role("button", name=signup_name)
    ).filter(visible=True).first
    expect(signup, "IT-79R1S1: the public UAD page must offer signup").to_be_visible()
    signup.click()

    body = page.locator("body")
    expect(body, "Explain how to create the customer account").to_contain_text(
        re.compile(r"\b(?:creat\w*|set\s*up|establish\w*|open\w*)\b.{0,90}\baccount\b", re.I | re.S),
        use_inner_text=True,
    )
    assert urlsplit(page.url).netloc == urlsplit(origin).netloc
    text = " ".join(body.inner_text().split())
    assert re.search(r"\b(?:new|create|establish|register|set up)\b.{0,75}"
                     r"\b(?:sign[\s-]*in|identity|login|credentials|WorkOS)\b", text, re.I), (
        "IT-79R1S1: explain how to establish a sign-in identity"
    )
    assert re.search(r"\b(?:existing|already|current)\b.{0,75}"
                     r"\b(?:sign[\s-]*in|identity|login|credentials|account)\b", text, re.I), (
        "IT-79R1S1: explain how to use an existing sign-in identity"
    )
    assert_no_onboarding(store)

    # Exercise the actual local route. Stop at the hosted authorization boundary.
    login = page.locator('a[href="/login"]').filter(visible=True).first
    expect(login).to_be_visible()
    login_url = urljoin(page.url, login.get_attribute("href"))
    assert login_url == origin + "/login"
    handoff = page.request.get(login_url, max_redirects=0)
    assert handoff.status in {302, 303, 307, 308}
    target = urlsplit(handoff.headers["location"])
    assert (target.scheme, target.netloc, target.path) == (
        "https", "api.workos.com", "/user_management/authorize",
    )
    query = parse_qs(target.query)
    assert query["provider"] == ["authkit"]
    assert query["client_id"] == ["client_test_it79"]
    assert query["redirect_uri"] == [origin + "/auth/callback"]
    assert_no_onboarding(store)
