"""Real hosted authentication shared in memory within one pytest session.

Every caller creates and closes its own browser context. Only authentication
cookies and provider-origin state are copied; application test mutations are
not added to the shared snapshot. No authentication state is written to disk.
"""

from copy import deepcopy
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit

import pytest


_SESSION = None
_SESSION_KEY = None


def discard_session():
    """Drop references to the reusable credentials and their identity key."""
    global _SESSION, _SESSION_KEY
    _SESSION = None
    _SESSION_KEY = None


def visible_sign_in_required(config):
    if not config.getoption("headed", default=False):
        pytest.fail(
            "Hosted sign-in is interactive. Use --headed -s and keep the "
            "local development application running.",
            pytrace=False,
        )


def session_state(profile, base):
    """Return an independent snapshot, never the mutable cached object."""
    key = (base.rstrip("/"), profile["user_account_id"])
    if key == _SESSION_KEY and _SESSION is not None:
        return deepcopy(_SESSION)
    return {"cookies": [], "origins": []}


def _domain_matches(host, domain):
    domain = domain.lstrip(".").lower()
    host = (host or "").lower()
    return bool(domain and host) and (
        host == domain or host.endswith("." + domain)
    )


def remember_session(page, profile, base):
    """Cache real, verified authentication, excluding application test state."""
    global _SESSION, _SESSION_KEY
    base = base.rstrip("/")
    response = page.context.request.get(
        base + "/account/context", timeout=30000
    )
    assert response.status == 200, (
        "Only a genuinely authenticated matching user session may be reused."
    )
    assert response.json()["user_account_id"] == profile["user_account_id"], (
        "Only a genuinely authenticated matching user session may be reused."
    )
    app_host = urlsplit(base).hostname
    provider_host = profile.get("hosted_sign_in_hostname", "").lower()
    snapshot = page.context.storage_state()
    cookies = []
    for cookie in snapshot["cookies"]:
        application_auth = (
            cookie["name"] == "wos_session"
            and _domain_matches(app_host, cookie["domain"])
        )
        provider_auth = (
            provider_host != app_host
            and _domain_matches(provider_host, cookie["domain"])
        )
        if application_auth or provider_auth:
            cookies.append(cookie)
    origins = [
        item for item in snapshot["origins"]
        if provider_host
        and provider_host != app_host
        and urlsplit(item["origin"]).hostname == provider_host
    ]
    assert any(
        item["name"] == "wos_session"
        and _domain_matches(app_host, item["domain"])
        for item in cookies
    ), "Verified authentication did not provide a reusable application cookie."
    _SESSION = deepcopy({"cookies": cookies, "origins": origins})
    _SESSION_KEY = (base, profile["user_account_id"])


def wait_for_verified_account(page, profile, base):
    base = base.rstrip("/")
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        location = urlsplit(page.url)
        if location.path == "/redirect-uri-invalid":
            pytest.fail(
                "WorkOS rejected the callback. Verify the server's configured "
                "redirect URI and client environment.", pytrace=False,
            )
        if location.netloc == urlsplit(base).netloc:
            if location.path == "/auth/callback":
                pytest.fail(
                    "The authentication callback did not complete. Check the "
                    "server's sanitized callback diagnostics.", pytrace=False,
                )
            response = page.context.request.get(
                base + "/account/context", timeout=30000
            )
            if response.status == 200:
                assert response.json()["user_account_id"] == profile["user_account_id"], (
                    "Sign in as the designated test-profile user."
                )
                remember_session(page, profile, base)
                return
            if response.status != 401:
                pytest.fail(
                    "Account linkage or authorization failed after sign-in "
                    f"(HTTP {response.status}). No new identity was substituted.",
                    pytrace=False,
                )
        page.wait_for_timeout(250)
    pytest.fail(
        "Hosted sign-in did not complete within three minutes. Complete "
        "verification in the visible browser using the prepared identity.",
        pytrace=False,
    )


def sign_in(page, profile, base):
    """Reuse valid authentication; request sign-in only after HTTP 401."""
    base = base.rstrip("/")
    response = page.context.request.get(
        base + "/account/context", timeout=30000
    )
    if response.status == 200:
        assert response.json()["user_account_id"] == profile["user_account_id"]
        remember_session(page, profile, base)
        return
    if response.status != 401:
        pytest.fail(
            f"Account context failed (HTTP {response.status}); this is not "
            "an instruction to repeat sign-in.", pytrace=False,
        )
    discard_session()
    provider_seen = []
    callback_seen = []
    origin = urlsplit(base)

    def observe(request):
        location = urlsplit(request.url)
        if location.hostname == profile.get("hosted_sign_in_hostname"):
            provider_seen.append(True)
        if (
            (location.scheme, location.netloc) == (origin.scheme, origin.netloc)
            and location.path == "/auth/callback"
        ):
            callback_seen.append(True)

    page.on("request", observe)
    try:
        print(
            "\nComplete real WorkOS sign-in using the prepared test user. "
            "Authentication will be reused in isolated contexts while valid.",
            flush=True,
        )
        page.goto(base + "/login", wait_until="domcontentloaded", timeout=30000)
        wait_for_verified_account(page, profile, base)
        assert provider_seen, "Sign-in must reach the configured hosted provider."
        assert callback_seen, "Sign-in must return through the real application callback."
    except BaseException:
        discard_session()
        raise
    finally:
        page.remove_listener("request", observe)


def cycle_baseline(profile):
    root = Path(__file__).resolve().parents[1]
    store = Path(os.environ.get(
        "UAD_CUSTOMER_STORE", str(root / "data/customer-validation.sqlite3")
    )).resolve()
    assert store.is_file(), (
        f"Use the initialized store shared with the running server: {store}"
    )
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True) as db:
        return [row[0] for row in db.execute(
            "SELECT validation_cycle_id FROM account_validation_cycles "
            "WHERE customer_account_id=?", (profile["customer_account_id"],),
        )]
