"""IT-66BR1S1 (requested as IT-66R1S1): real browser account entry.

Requires the running local application, its shared SQLite customer store,
the prepared identity profile, and interactive hosted sign-in. No identities,
cookies, memberships or validation results are fabricated. No cycles are
created deliberately. Missing prerequisites are SETUP failures, not product RED.
"""
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _inventory(store, account_id):
    """Read only this account's cycle/submission/attempt identities."""
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True, timeout=10) as db:
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert "account_validation_cycles" in tables, "SETUP: initialize the application's customer store."
        result = {"cycles": tuple(db.execute(
            "SELECT validation_cycle_id,state FROM account_validation_cycles "
            "WHERE customer_account_id=? ORDER BY validation_cycle_id", (account_id,),
        ))}
        for table, key in (("cv_submissions", "submission_id"), ("cv_attempts", "attempt_id")):
            result[table] = tuple(db.execute(
                f"SELECT t.{key} FROM {table} t JOIN account_validation_cycles c "
                "ON c.validation_cycle_id=t.cycle_id WHERE c.customer_account_id=? "
                f"ORDER BY t.{key}", (account_id,),
            )) if table in tables else ()
        return result


@pytest.mark.explicit_playwright
def test_it_66_r1_s1_reach_account_validation_after_sign_in():
    from playwright.sync_api import sync_playwright, expect, TimeoutError as BrowserTimeout

    base = os.environ.get("UAD_IT66_BASE_URL", "http://localhost:4000").rstrip("/")
    profile_path = Path(os.environ.get(
        "UAD_IT66_CUSTOMER_PROFILE",
        str(ROOT / "tests/fixtures/it_64/r1/s1/customer-profile.json"),
    )).resolve()
    store = Path(os.environ.get(
        "UAD_CUSTOMER_STORE", str(ROOT / "data/customer-validation.sqlite3"),
    )).resolve()
    assert profile_path.is_file(), "SETUP: supply the prepared customer-profile JSON."
    assert store.is_file(), "SETUP: use the same UAD_CUSTOMER_STORE as the running server."
    profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    required = {
        "user_account_id", "display_name", "customer_account_id",
        "customer_account_label", "operating_mode", "hosted_sign_in_hostname",
    }
    assert required <= profile.keys(), "SETUP: customer profile is incomplete."
    assert profile["operating_mode"] in {"standard", "developer"}, (
        "SETUP: this scenario requires governed account-owned validation, not Demo."
    )
    account_id = profile["customer_account_id"]
    before = _inventory(store, account_id)
    creation_requests = []
    saw_callback = []
    origin = urlsplit(base)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()

        def observe(request):
            parsed = urlsplit(request.url)
            if (parsed.scheme, parsed.netloc) != (origin.scheme, origin.netloc):
                return
            # Record no query strings, headers, bodies or authentication codes.
            if parsed.path == "/auth/callback":
                saw_callback.append(True)
            if request.method == "POST" and (
                parsed.path.startswith("/validation-cycles")
                or parsed.path.startswith("/validate/")
            ):
                creation_requests.append(parsed.path)

        page.on("request", observe)
        try:
            page.goto(base + "/", wait_until="domcontentloaded", timeout=30000)
            sign_in = page.get_by_role("link", name=re.compile(r"^sign in$", re.I))
            expect(sign_in.first).to_be_visible()
            sign_in.first.click()
            try:
                page.wait_for_url(
                    lambda url: urlsplit(url).hostname == profile["hosted_sign_in_hostname"],
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
            except BrowserTimeout:
                # Never expose query strings, fragments, tokens or page content.
                current_host = urlsplit(page.url).hostname or "(no hostname)"
                expected_host = profile["hosted_sign_in_hostname"]
                pytest.fail(
                    "Hosted sign-in entry did not complete. "
                    f"Expected hostname: {expected_host}; observed hostname: {current_host}. "
                    "If these differ, investigate the running server's sign-in "
                    "redirect and the prepared profile. If they match, the hosted "
                    "page did not reach DOM readiness within 30 seconds. "
                    "Account-page behavior has not yet been tested.",
                    pytrace=False,
                )
            print(
                "\nComplete real sign-in in the browser opened by this test. "
                "Use the prepared test user; do not create a replacement account. "
                "You have three minutes. Do not upload a report.",
                flush=True,
            )
            try:
                page.wait_for_url(
                    lambda url: (
                        urlsplit(url).netloc == origin.netloc
                        and urlsplit(url).path != "/auth/callback"
                    ),
                    wait_until="domcontentloaded",
                    timeout=180000,
                )
            except BrowserTimeout:
                pytest.fail(
                    "SETUP: real hosted sign-in did not complete within three minutes. "
                    "Check verification delivery and server callback configuration.",
                    pytrace=False,
                )
            assert saw_callback, "Sign-in must return through the real application callback."
            links = page.locator("a[href]")
            chosen = None
            for index in range(links.count()):
                link = links.nth(index)
                href = link.get_attribute("href") or ""
                parsed = urlsplit(href)
                if (
                    parsed.path.rstrip("/") == "/validation"
                    and parse_qs(parsed.query).get("customer_account_id") == [account_id]
                    and link.is_visible()
                ):
                    chosen = link
                    break
            assert chosen is not None, "The signed-in browser must offer this account's validation link."
            chosen.click()
            expect(page.get_by_role("heading", name="Account report validation", exact=True)).to_be_visible()
            user = page.locator("#authenticated-user")
            expect(user).to_have_attribute("data-user-account-id", profile["user_account_id"])
            expect(user).to_contain_text(profile["display_name"])
            account = page.locator("#selected-customer-account")
            expect(account).to_have_attribute("data-customer-account-id", account_id)
            expect(account).to_contain_text(profile["customer_account_label"])
            mode = page.locator("#operating-mode")
            expect(mode).to_have_attribute("data-operating-mode", profile["operating_mode"])
            expect(mode).to_contain_text(profile["operating_mode"].title())
            expect(page.get_by_text(re.compile(r"^Demo(?: mode)?$", re.I))).to_have_count(0)
            expect(page.locator('[data-operating-mode="demo"]')).to_have_count(0)
            action = page.get_by_role("button", name="New validation cycle", exact=True)
            expect(action).to_be_visible()
            expect(action).to_be_enabled()

            # Use the browser's authenticated HTTP context; never manufacture a session.
            response = context.request.get(
                base + "/validation-cycles?" + urlencode({"customer_account_id": account_id}),
                timeout=30000,
            )
            assert response.status == 200, "Authenticated account inventory must be retrievable."
            inventory = response.json()
            assert inventory["customer_account_id"] == account_id
            assert sorted(row["validation_cycle_id"] for row in inventory["cycles"]) == sorted(
                row[0] for row in before["cycles"]
            ), "Sign-in and page entry must not create a cycle."
            assert not creation_requests, "Page entry must not submit a creation/validation request."
            assert _inventory(store, account_id) == before, (
                "Sign-in and page entry must preserve persisted cycles, submissions and attempts."
            )
        finally:
            context.close()
            browser.close()
