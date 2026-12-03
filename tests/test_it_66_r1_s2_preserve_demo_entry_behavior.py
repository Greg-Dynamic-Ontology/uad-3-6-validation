"""IT-66R1S2: real-browser Demo entry, without sign-in or account side effects.

Run against the local test application and its matching SQLite store, with no
concurrent customer activity. Reads aggregate counts only; never modifies the
store or creates a user, account, cycle, payment, or credit fixture.
"""
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _counts(store):
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True, timeout=10) as db:
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert {"entry_users", "entry_accounts", "account_validation_cycles"} <= tables, (
            "SETUP: use the initialized customer store belonging to the running test server."
        )
        result = {}
        for table in (
            "entry_users", "entry_accounts", "entry_memberships",
            "account_validation_cycles", "cv_submissions", "cv_attempts",
            "cv_credit_lots", "cv_credit_history",
        ):
            result[table] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] if table in tables else 0
        result["remaining_credits"] = db.execute(
            "SELECT COALESCE(SUM(remaining),0) FROM cv_credit_lots"
        ).fetchone()[0] if "cv_credit_lots" in tables else 0
        return result


@pytest.mark.explicit_playwright
def test_it_66_r1_s2_preserve_demo_entry_behavior():
    from playwright.sync_api import sync_playwright, expect

    base = os.environ.get("UAD_IT66_BASE_URL", "http://localhost:4000").rstrip("/")
    store = Path(os.environ.get(
        "UAD_CUSTOMER_STORE", str(ROOT / "data/customer-validation.sqlite3"),
    )).resolve()
    assert store.is_file(), "SETUP: start UAD with its initialized test customer store."
    before = _counts(store)
    mutations = []
    origin = urlsplit(base)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context()  # Fresh visitor: no saved sign-in session.
        page = context.new_page()

        def observe(request):
            parsed = urlsplit(request.url)
            if (
                parsed.netloc == origin.netloc
                and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            ):
                # Never retain headers, cookies, query strings or request bodies.
                mutations.append((request.method, parsed.path))

        page.on("request", observe)
        try:
            page.goto(base + "/", wait_until="networkidle", timeout=30000)
            disclosure = page.locator("#demo-mode-disclosure")
            expect(disclosure).to_be_visible()
            expect(disclosure.get_by_role("heading", name="Continue in Demo Mode?")).to_be_visible()
            for limitation in (
                "Demo mode does not provide customer-owned validation cycles.",
                "Demo mode does not retain account validation history.",
                "Demo mode does not support corrected submissions within an existing cycle.",
                "Demo mode does not purchase, hold, or consume account credits.",
            ):
                expect(disclosure).to_contain_text(limitation)

            disclosure.get_by_role("button", name="Cancel", exact=True).click()
            expect(disclosure).not_to_be_visible()
            assert urlsplit(page.url).path in {"", "/"}
            expect(page.locator(".demo-mode-indicator")).to_be_visible()
            expect(page.locator(".demo-mode-indicator")).to_have_text("Demo Mode")
            expect(page.get_by_role("link", name="Documentation", exact=True)).to_be_visible()
            assert _counts(store) == before, "Cancelling disclosure must have no account side effects."

            page.get_by_role("link", name="Run Validation", exact=True).click()
            expect(disclosure).to_be_visible()
            assert urlsplit(page.url).path in {"", "/"}
            disclosure.get_by_role("button", name="Continue in Demo Mode", exact=True).click()
            page.wait_for_url(
                lambda url: urlsplit(url).path.rstrip("/") == "/validation",
                wait_until="networkidle", timeout=30000,
            )
            expect(page.locator("body")).to_have_attribute("data-operating-mode", "demo")
            expect(page.locator(".demo-mode-indicator")).to_be_visible()
            expect(page.locator(".demo-mode-indicator")).to_have_text("Demo Mode")
            expect(page.get_by_role("button", name="Validate Appraisal", exact=True)).to_be_visible()
            expect(page.locator("#authenticated-user")).to_have_count(0)
            expect(page.locator("#selected-customer-account")).to_have_count(0)

            # Read-only HTTP check using this exact browser session.
            response = context.request.get(base + "/account/context", timeout=30000)
            assert response.status == 401, (
                "Continuing as a Demo visitor must not establish authenticated account access."
            )
            assert not mutations, (
                "Demo entry must not issue a mutating API request; observed "
                f"method/path pairs: {mutations}"
            )
            assert _counts(store) == before, (
                "Demo entry must not create users, accounts, memberships or customer cycles, "
                "or change account credits or credit history."
            )
        finally:
            context.close()
            browser.close()
