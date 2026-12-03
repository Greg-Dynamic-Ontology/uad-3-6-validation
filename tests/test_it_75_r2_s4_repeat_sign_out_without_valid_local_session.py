"""IT-75R2S4: Repeat sign-out without a valid local session.

Requires the running UAD test server and the prepared customer profile/store.
Requires no interactive sign-in, verification email, or WorkOS dashboard action.

The customer-store checks read only records belonging to the prepared account.
Run against a quiet test account and the same store used by the running server.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urljoin, urlsplit

import pytest


ROOT = Path(__file__).resolve().parents[1]
SESSION_COOKIE = "wos_session"


def _require(condition, message):
    if not condition:
        pytest.fail(message, pytrace=False)


def _snapshot(store, account_id):
    """Read account-scoped rows without displaying customer information."""
    queries = {
        "entry_accounts": ("customer_account_id=?", (account_id,)),
        "entry_memberships": ("customer_account_id=?", (account_id,)),
        "entry_audit": ("customer_account_id=?", (account_id,)),
        "account_validation_cycles": ("customer_account_id=?", (account_id,)),
        "cv_requests": ("account_id=?", (account_id,)),
        "cv_credit_lots": ("account_id=?", (account_id,)),
        "cv_credit_history": (
            "json_extract(document, '$.customer_account_id')=?",
            (account_id,),
        ),
    }
    for table in (
        "cv_cycles",
        "cv_submissions",
        "cv_attempts",
        "cv_results",
        "cv_events",
    ):
        queries[table] = (
            "cycle_id IN (SELECT validation_cycle_id "
            "FROM account_validation_cycles WHERE customer_account_id=?)",
            (account_id,),
        )

    result = {}
    try:
        with sqlite3.connect(
            store.as_uri() + "?mode=ro", uri=True, timeout=10
        ) as connection:
            connection.execute("BEGIN")
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            _require(
                {
                    "entry_accounts",
                    "entry_memberships",
                    "account_validation_cycles",
                } <= tables,
                "SETUP BLOCKED: customer store is not initialized.",
            )
            for table, (where, parameters) in queries.items():
                if table not in tables:
                    result[table] = ()
                    continue
                rows = connection.execute(
                    f"SELECT * FROM {table} WHERE {where}", parameters
                )
                result[table] = tuple(
                    sorted(
                        hashlib.sha256(
                            repr(tuple(row)).encode("utf-8")
                        ).hexdigest()
                        for row in rows
                    )
                )
    except sqlite3.Error:
        pytest.fail(
            "SETUP BLOCKED: cannot read the prepared account's customer store.",
            pytrace=False,
        )

    _require(
        bool(result["entry_accounts"]),
        "SETUP BLOCKED: prepared customer account is absent from this store.",
    )
    return result


@pytest.mark.explicit_playwright
def test_it_75_r2_s4_repeat_sign_out_without_valid_local_session():
    from playwright.sync_api import Error as BrowserError
    from playwright.sync_api import sync_playwright

    base = os.getenv(
        "UAD_IT75_BASE_URL",
        os.getenv("UAD_IT66_BASE_URL", "http://localhost:4000"),
    ).rstrip("/")
    origin = urlsplit(base)
    _require(
        origin.scheme in {"http", "https"}
        and bool(origin.netloc)
        and not origin.username
        and not origin.password
        and origin.path in {"", "/"}
        and not origin.query
        and not origin.fragment,
        "SETUP BLOCKED: the base URL must contain only scheme, host and port.",
    )

    profile_path = Path(
        os.getenv(
            "UAD_IT66_CUSTOMER_PROFILE",
            str(ROOT / "tests/fixtures/it_64/r1/s1/customer-profile.json"),
        )
    ).resolve()
    store = Path(
        os.getenv(
            "UAD_CUSTOMER_STORE",
            str(ROOT / "data/customer-validation.sqlite3"),
        )
    ).resolve()
    _require(
        profile_path.is_file() and store.is_file(),
        "SETUP BLOCKED: prepared customer profile and server store are required.",
    )
    try:
        profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pytest.fail("SETUP BLOCKED: cannot read customer profile.", pytrace=False)

    _require(
        isinstance(profile, dict)
        and all(
            isinstance(profile.get(key), str) and profile[key].strip()
            for key in ("customer_account_id", "user_account_id")
        ),
        "SETUP BLOCKED: customer profile must identify the account and user.",
    )
    account_id = profile["customer_account_id"]
    before = _snapshot(store, account_id)

    def is_local(url):
        parsed = urlsplit(url)
        return (parsed.scheme, parsed.netloc) == (
            origin.scheme,
            origin.netloc,
        )

    phase = "SETUP: opening the public signed-out page"

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(10000)
        try:
            response = page.goto(
                base + "/signed-out",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            _require(
                response is not None and response.status == 200,
                "SETUP BLOCKED: the previously completed public signed-out "
                "page must be available on the running server.",
            )

            # Deliberately malformed test data, never a real session or identity.
            context.add_cookies(
                [{
                    "name": SESSION_COOKIE,
                    "value": "it75r2s4-deliberately-invalid-session",
                    "url": base + "/",
                    "httpOnly": True,
                    "sameSite": "Lax",
                }]
            )

            for attempt in (1, 2):
                phase = f"IT-75R2S4: sign-out attempt {attempt}"

                if attempt == 2:
                    _require(
                        not any(
                            cookie["name"] == SESSION_COOKIE
                            for cookie in context.cookies(base + "/")
                        ),
                        "The repeated request must start without a session cookie.",
                    )

                # Matches the existing IT-75 same-origin POST contract.
                # The browser context's request client shares its cookie jar.
                result = context.request.post(
                    base + "/logout",
                    headers={
                        "Origin": base,
                        "Referer": base + "/signed-out",
                    },
                    max_redirects=0,
                    timeout=30000,
                )
                _require(
                    result.status in {302, 303},
                    "IT-75R2S4 requires permitted POST /logout without a valid "
                    "session to return the visitor to /signed-out; "
                    f"attempt {attempt} returned HTTP {result.status}.",
                )

                destination = urljoin(
                    base + "/logout", result.headers.get("location", "")
                )
                parsed = urlsplit(destination)
                _require(
                    is_local(destination)
                    and parsed.path == "/signed-out"
                    and not parsed.query
                    and not parsed.fragment,
                    "Sign-out without a valid local session must return directly "
                    "to the public signed-out page without identity parameters.",
                )
                _require(
                    not any(
                        cookie["name"] == SESSION_COOKIE
                        for cookie in context.cookies(base + "/")
                    ),
                    "IT-75R2S4 requires the unusable local session cookie "
                    "to be removed.",
                )

                response = page.goto(
                    destination,
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                _require(
                    response is not None
                    and response.status == 200
                    and is_local(page.url)
                    and urlsplit(page.url).path == "/signed-out",
                    "The visitor must reach /signed-out without signing in.",
                )

                body = page.locator("body").inner_text()
                _require(
                    page.locator(
                        "#authenticated-user, #selected-customer-account, "
                        "[data-user-account-id], [data-customer-account-id]"
                    ).count() == 0,
                    "The public return page must not display former user "
                    "or customer-account context.",
                )
                _require(
                    all(
                        profile[key] not in page.content()
                        for key in ("user_account_id", "customer_account_id")
                    ),
                    "The public return page must not disclose the prepared "
                    "user or customer-account identifiers.",
                )
                _require(
                    not re.search(
                        r"\b(?:revoked|terminated|ended)\b",
                        body,
                        re.IGNORECASE,
                    ),
                    "Without an identified WorkOS session, the return page "
                    "must not claim session revocation or termination.",
                )

                # Check immediately after each attempt, not just after both.
                _require(
                    _snapshot(store, account_id) == before,
                    "IT-75R2S4 requires the prepared account, memberships, "
                    "credits, validation work and history to remain unchanged.",
                )

        except BrowserError:
            pytest.fail(
                phase + " could not complete. Check that the test server "
                "is running. Browser details are withheld to avoid exposing "
                "authentication URLs.",
                pytrace=False,
            )
        finally:
            context.close()
            browser.close()