"""IT-75R2S1: real-browser sign-out, with explicit WorkOS LQAS evidence.

Run with pytest -s. Complete real sign-in in the browser, then follow the
terminal prompts. No mocked identity, fabricated session, or automatic pass.
Use the same prepared test profile/store as IT-66R1S1 and a quiet test account.
WorkOS session termination is checked manually in the dashboard; the automated
checks alone do not prove provider revocation. Never enter credentials here.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlencode, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _require(condition, message):
    if not condition:
        pytest.fail(message, pytrace=False)


def _confirm(prompt, expected):
    try:
        answer = input(prompt).strip()
    except (EOFError, OSError):
        pytest.fail("SETUP BLOCKED: run with -s in an interactive terminal.", pytrace=False)
    _require(answer == expected, "LQAS not confirmed: " + expected)


def _snapshot(store, account_id):
    """Hash complete rows scoped to this designated account, without logging data."""
    queries = {
        "entry_accounts": ("customer_account_id=?", (account_id,)),
        "entry_memberships": ("customer_account_id=?", (account_id,)),
        "entry_audit": ("customer_account_id=?", (account_id,)),
        "account_validation_cycles": ("customer_account_id=?", (account_id,)),
        "cv_requests": ("account_id=?", (account_id,)),
        "cv_credit_lots": ("account_id=?", (account_id,)),
        "cv_credit_history": (
            "json_extract(document, '$.customer_account_id')=?", (account_id,)
        ),
    }
    for table in ("cv_cycles", "cv_submissions", "cv_attempts", "cv_results", "cv_events"):
        queries[table] = (
            "cycle_id IN (SELECT validation_cycle_id FROM account_validation_cycles "
            "WHERE customer_account_id=?)", (account_id,),
        )
    result = {}
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True, timeout=10) as db:
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        _require({"entry_accounts", "entry_memberships", "account_validation_cycles"} <= tables,
                 "SETUP BLOCKED: customer store is not initialized.")
        for table, (where, parameters) in queries.items():
            if table not in tables:
                result[table] = ()
                continue
            rows = db.execute(f"SELECT * FROM {table} WHERE {where}", parameters)
            result[table] = tuple(sorted(
                hashlib.sha256(repr(tuple(row)).encode("utf-8")).hexdigest()
                for row in rows
            ))
    _require(bool(result["entry_accounts"]), "SETUP BLOCKED: prepared account not in this store.")
    return result


@pytest.mark.explicit_playwright
def test_it_75_r2_s1_sign_out_from_customer_account_page():
    from playwright.sync_api import sync_playwright, Error as BrowserError, TimeoutError as BrowserTimeout

    base = os.getenv("UAD_IT75_BASE_URL", os.getenv("UAD_IT66_BASE_URL", "http://localhost:4000")).rstrip("/")
    profile_path = Path(os.getenv(
        "UAD_IT66_CUSTOMER_PROFILE",
        str(ROOT / "tests/fixtures/it_64/r1/s1/customer-profile.json"),
    )).resolve()
    store = Path(os.getenv("UAD_CUSTOMER_STORE", str(ROOT / "data/customer-validation.sqlite3"))).resolve()
    _require(profile_path.is_file() and store.is_file(),
             "SETUP BLOCKED: prepared IT-66 profile and running server's customer store are required.")
    profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    _require({"customer_account_id", "user_account_id", "hosted_sign_in_hostname"} <= profile.keys(),
             "SETUP BLOCKED: prepared profile is incomplete.")
    account_id = profile["customer_account_id"]
    origin = urlsplit(base)
    phase = "SETUP: opening hosted sign-in"
    logout_posts = []
    callback_seen = []
    callback_statuses = []

    def local(url):
        parsed = urlsplit(url)
        return (parsed.scheme, parsed.netloc) == (origin.scheme, origin.netloc)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(10000)

        def observe(request):
            if not local(request.url):
                return
            path = urlsplit(request.url).path
            if path == "/auth/callback":
                callback_seen.append(True)
            if path == "/logout" and request.method == "POST":
                # Retain only whether the browser supplied its own origin.
                logout_posts.append(request.header_value("origin") == base)

        page.on("request", observe)

        def observe_response(response):
            if local(response.url) and urlsplit(response.url).path == "/auth/callback":
                callback_statuses.append(response.status)

        page.on("response", observe_response)
        try:
            print("\nComplete real sign-in using the prepared test user. You have three minutes.", flush=True)
            page.goto(base + "/login", wait_until="domcontentloaded", timeout=30000)
            _require((urlsplit(page.url).hostname == profile["hosted_sign_in_hostname"]) or (local(page.url) and bool(callback_seen)),
                     "SETUP BLOCKED: /login did not reach the configured hosted sign-in page.")
            phase = "SETUP: waiting for completed authentication (180 seconds)"
            page.wait_for_url(
                lambda url: local(url) and urlsplit(url).path not in {"/login", "/auth/callback"},
                wait_until="domcontentloaded", timeout=180000,
            )
            _require(bool(callback_seen), "SETUP BLOCKED: no real authentication callback observed.")
            phase = "SETUP: opening prepared customer-account page"
            account_url = base + "/validation/?" + urlencode({"customer_account_id": account_id})
            response = page.goto(account_url, wait_until="domcontentloaded", timeout=30000)
            _require(response is not None and response.status == 200,
                     "SETUP BLOCKED: signed-in user cannot open the prepared account page.")
            phase = "SETUP: locating verified user marker on account page"
            _require(page.locator("#authenticated-user").get_attribute("data-user-account-id") == profile["user_account_id"],
                     "SETUP BLOCKED: signed-in user differs from the prepared test user.")
            phase = "SETUP: locating selected-account marker on account page"
            _require(page.locator("#selected-customer-account").get_attribute("data-customer-account-id") == account_id,
                     "SETUP BLOCKED: wrong customer account selected.")

            phase = "IT-75R2S1: visible Sign out action"
            action = page.get_by_role("button", name="Sign out", exact=True).or_(
                page.get_by_role("link", name="Sign out", exact=True)
            )
            _require(action.count() == 1 and action.first.is_visible(),
                     "IT-75R2S1 requires a visible Sign out action on the customer-account page.")
            before = _snapshot(store, account_id)

            # LQAS: identify this newly created session before the test ends it.
            _confirm(
                "\nIn your separate browser, open WorkOS > Users > this test user > Sessions. "
                "Confirm the environment matches this server. Identify the active session "
                "created by this test using its creation time and browser details. "
                "Keep its detail page open. Do not revoke it manually. "
                "Type SESSION IDENTIFIED (or anything else to stop): ",
                "SESSION IDENTIFIED",
            )

            # A same-origin header alone is not proof of server-side protection.
            phase = "IT-75R2S1: protected logout POST"
            rejected = context.request.post(
                base + "/logout", headers={"Origin": "https://untrusted.example"},
                max_redirects=0, timeout=30000,
            )
            _require(rejected.status in {400, 403},
                     "IT-75R2S1 requires logout to reject an untrusted POST.")
            still_signed_in = context.request.get(base + "/account/context", max_redirects=0, timeout=30000)
            _require(still_signed_in.status == 200,
                     "Rejected logout must leave the legitimate session usable.")

            phase = "IT-75R2S1: sign-out and return"
            action.first.click()
            page.wait_for_url(
                lambda url: local(url) and urlsplit(url).path == "/signed-out",
                wait_until="domcontentloaded", timeout=30000,
            )
            _require(logout_posts == [True],
                     "IT-75R2S1 requires one browser POST /logout carrying the application origin.")
            _require(not any(c["name"] == "wos_session" and c["value"] for c in context.cookies(base)),
                     "IT-75R2S1 requires the local session cookie to be cleared.")
            body = page.locator("body").inner_text()
            _require(bool(re.search(r"(?:you (?:have been|are)|successfully) signed out|sign.out (?:complete|successful)", body, re.I)),
                     "IT-75R2S1 requires a signed-out completion message.")
            for label, path in (("Sign in", "/login"), ("Home", "/")):
                link = page.get_by_role("link", name=label, exact=True)
                _require(link.count() == 1 and link.is_visible(), f"Signed-out page must offer {label}.")
                _require(urlsplit(link.get_attribute("href") or "").path == path,
                         f"Signed-out {label} must point to {path}.")
            _require(account_id not in body and profile["user_account_id"] not in body,
                     "Signed-out page must not retain selected-account or user identifiers.")
            _require(page.locator("#selected-customer-account, #authenticated-user").count() == 0,
                     "Signed-out page must clear the displayed account context.")
            denied = context.request.get(base + "/account/context", max_redirects=0, timeout=30000)
            _require(denied.status == 401, "Local account context must require authentication after logout.")

            _confirm(
                "\nRefresh the SAME WorkOS session's detail page. Confirm it is now ended/revoked, "
                "not active. Do not end it manually. If the dashboard does not establish this, "
                "do not confirm. Type SESSION ENDED (or anything else to fail): ",
                "SESSION ENDED",
            )
            _require(_snapshot(store, account_id) == before,
                     "IT-75R2S1 requires account, memberships, credits, validation work and history to remain unchanged.")
        except BrowserError as error:
            # Report only fixed categories and HTTP status codes, never raw errors,
            # URLs, query strings, page text, credentials, or session identifiers.
            raw = str(error)
            if isinstance(error, BrowserTimeout):
                reason = "timed out"
            elif "ERR_CONNECTION_REFUSED" in raw:
                reason = "connection refused; check the server in Local"
            elif "ERR_NAME_NOT_RESOLVED" in raw:
                reason = "hostname resolution failed"
            elif "interrupted by another navigation" in raw or "ERR_ABORTED" in raw:
                reason = "navigation was interrupted"
            elif "closed" in raw.lower():
                reason = "browser, context, or page closed"
            elif "strict mode violation" in raw:
                reason = "page locator matched multiple elements"
            else:
                reason = "browser operation failed"
            location = "application" if local(page.url) else "outside application"
            statuses = ", ".join(map(str, callback_statuses)) or "none observed"
            classification = (
                "Sign-out assertions were not reached; this is a setup failure."
                if phase.startswith("SETUP:") else
                "The sign-out scenario did not complete."
            )
            pytest.fail(
                f"{phase}: {reason}. Browser location: {location}. "
                f"Authentication callback HTTP statuses: {statuses}. {classification} "
                "Authentication URLs and raw browser details are withheld.",
                pytrace=False,
            )
        finally:
            context.close()
            browser.close()
