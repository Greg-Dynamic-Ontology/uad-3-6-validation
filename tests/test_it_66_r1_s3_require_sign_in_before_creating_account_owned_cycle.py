"""IT-66R1S3: unsigned-in account-cycle entry requires hosted sign-in.

Run against the local test application and its matching SQLite store, with no
concurrent customer activity. Reads aggregate counts only; never modifies the
store or creates a user, account, cycle, payment, or credit fixture.
"""
import os
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit, urlencode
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
def test_it_66_r1_s3_require_sign_in_before_creating_account_owned_cycle():
    from playwright.sync_api import sync_playwright, expect

    base = os.environ.get("UAD_IT66_BASE_URL", "http://localhost:4000").rstrip("/")
    profile_path = Path(os.environ.get(
        "UAD_IT66_CUSTOMER_PROFILE",
        str(ROOT / "tests/fixtures/it_64/r1/s1/customer-profile.json"),
    )).resolve()
    store = Path(os.environ.get(
        "UAD_CUSTOMER_STORE", str(ROOT / "data/customer-validation.sqlite3"),
    )).resolve()
    assert profile_path.is_file(), "SETUP: supply the prepared test customer profile."
    assert store.is_file(), "SETUP: use the running application's initialized test store."
    profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    account_id = profile["customer_account_id"]
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True, timeout=10) as db:
        assert db.execute(
            "SELECT 1 FROM entry_accounts WHERE customer_account_id=?", (account_id,),
        ).fetchone(), "SETUP: the prepared account must exist in the server's store."
        # Read identifiers only from the designated test account for disclosure
        # checks. Do not copy report contents or other accounts' history.
        cycle_ids = [row[0] for row in db.execute(
            "SELECT validation_cycle_id FROM account_validation_cycles WHERE customer_account_id=?",
            (account_id,),
        )]
    before = _counts(store)
    writes = []
    origin = urlsplit(base)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()

        def observe(request):
            parsed = urlsplit(request.url)
            if parsed.netloc == origin.netloc and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                writes.append((request.method, parsed.path))

        page.on("request", observe)
        try:
            # A bookmarked/account-specific new-cycle entry must not acquire
            # authority merely from its customer_account_id query parameter.
            response = page.goto(
                base + "/validation/?" + urlencode({"customer_account_id": account_id}),
                wait_until="domcontentloaded", timeout=30000,
            )
            assert response is not None and response.status == 401, (
                "Unsigned-in account-cycle entry must require authentication."
            )
            expect(page.get_by_role(
                "heading", name="Sign in for account validation", exact=True,
            )).to_be_visible()
            sign_in = page.get_by_role("link", name="Sign in", exact=True)
            expect(sign_in).to_be_visible()
            expect(sign_in).to_have_attribute("href", "/login")
            expect(page.get_by_role("button", name="New validation cycle", exact=True)).to_have_count(0)
            expect(page.locator("#authenticated-user")).to_have_count(0)
            expect(page.locator("#selected-customer-account")).to_have_count(0)
            content = page.content()
            for protected in (
                profile["user_account_id"], profile["customer_account_label"],
                account_id, *cycle_ids,
            ):
                assert protected not in content, "The authentication challenge disclosed customer details."
            assert not writes, "An unsigned-in entry request must not initiate a write."
            assert _counts(store) == before, (
                "Unsigned-in entry must not create account cycles or submissions, or debit credits."
            )

            # Follow the actual application sign-in link; do not authenticate.
            # Completing authentication belongs to R1S1.
            sign_in.click()
            page.wait_for_url(
                lambda url: urlsplit(url).hostname == profile["hosted_sign_in_hostname"],
                wait_until="domcontentloaded", timeout=30000,
            )
            assert _counts(store) == before
            assert not writes, "Starting hosted sign-in must not create a customer cycle."
        finally:
            context.close()
            browser.close()
