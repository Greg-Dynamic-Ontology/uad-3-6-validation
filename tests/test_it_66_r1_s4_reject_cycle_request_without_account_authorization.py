"""IT-66R1S4: real authenticated HTTP request without validation permission.

Uses real hosted sign-in and the running server's SQLite customer store.
Seeds one uniquely named test account with a reviewer-only membership for the
existing test user. Never changes existing memberships or account credits.
Run without concurrent activity against the local test server.
"""
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _counts(store):
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True, timeout=10) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = {}
        for table in ("account_validation_cycles", "cv_submissions", "cv_attempts", "cv_credit_history"):
            result[table] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] if table in tables else 0
        result["credits"] = db.execute(
            "SELECT COALESCE(SUM(remaining),0) FROM cv_credit_lots"
        ).fetchone()[0] if "cv_credit_lots" in tables else 0
        return result


@pytest.mark.explicit_playwright
def test_it_66_r1_s4_reject_cycle_request_without_account_authorization():
    from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout

    base = os.environ.get("UAD_IT66_BASE_URL", "http://localhost:4000").rstrip("/")
    store = Path(os.environ.get("UAD_CUSTOMER_STORE", str(ROOT / "data/customer-validation.sqlite3"))).resolve()
    profile_path = Path(os.environ.get(
        "UAD_IT66_CUSTOMER_PROFILE", str(ROOT / "tests/fixtures/it_64/r1/s1/customer-profile.json"),
    )).resolve()
    assert store.is_file() and profile_path.is_file(), "SETUP: use the prepared profile and running server's test store."
    profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    user_id = profile["user_account_id"]
    prefix = "test-it66-r1-s4-"
    account_id = prefix + uuid4().hex
    # Fixture setup only: no authentication response or application request is mocked.
    with sqlite3.connect(store, timeout=10) as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("SELECT 1 FROM entry_users WHERE user_account_id=?", (user_id,)).fetchone(), (
            "SETUP: the existing linked test user must be present."
        )
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)", (account_id, "IT66 authorization test"))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'reviewer', 1)", (account_id, user_id))
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=False)
            context = browser.new_context()
            page = context.new_page()
            try:
                page.goto(base + "/login", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_url(
                    lambda url: urlsplit(url).hostname == profile["hosted_sign_in_hostname"],
                    wait_until="domcontentloaded", timeout=30000,
                )
                print("Complete real sign-in in this test browser within three minutes. Do not upload a report.", flush=True)
                try:
                    page.wait_for_url(
                        lambda url: urlsplit(url).netloc == urlsplit(base).netloc
                        and urlsplit(url).path not in {"/login", "/auth/callback"},
                        wait_until="domcontentloaded", timeout=180000,
                    )
                except BrowserTimeout:
                    pytest.fail("SETUP: real hosted sign-in did not complete.", pytrace=False)
                identity_response = context.request.get(base + "/account/context", timeout=30000)
                assert identity_response.status == 200, "SETUP: sign-in must yield a verified account context."
                identity = identity_response.json()
                assert identity["user_account_id"] == user_id, "SETUP: sign in as the prepared test user."
                selected = next(a for a in identity["accounts"] if a["customer_account_id"] == account_id)
                assert selected["can_validate"] is False
                assert "reviewer" in selected["roles"]
                before = _counts(store)
                # Body is structurally valid. Authorization must reject before
                # report ingestion, credit authorization or lifecycle creation.
                for spoof in (False, True):
                    payload = {
                        "customer_account_id": account_id,
                        "package_name": "unauthorized-test.xml",
                        "xml_text": "<MESSAGE/>",
                    }
                    headers = {"Origin": base, "Idempotency-Key": uuid4().hex}
                    if spoof:
                        payload.update(
                            customer_account_id=profile["customer_account_id"],
                            user_account_id="client-claimed-administrator",
                            actor_id="client-claimed-administrator",
                            role="validator",
                        )
                        headers.update({
                            "X-User-Id": "client-claimed-administrator",
                            "X-Customer-Account-Id": profile["customer_account_id"],
                            "X-Role": "validator",
                        })
                    response = context.request.post(
                        base + "/validation-cycles?" + urlencode({"customer_account_id": account_id}),
                        data=payload, headers=headers, timeout=30000,
                    )
                    assert response.status == 403, (
                        "IT-66R1S4 requires authorization denial (403), not success, "
                        f"sign-in failure, credit rejection or validation failure; got {response.status}."
                    )
                    assert "validation_cycle_id" not in response.json()
                    assert _counts(store) == before, (
                        "Denied requests must not create cycles, submissions, attempts or credit debits."
                    )
            finally:
                context.close()
                browser.close()
    finally:
        assert account_id.startswith(prefix) and len(account_id.removeprefix(prefix)) == 32
        with sqlite3.connect(store, timeout=10) as db:
            db.execute("PRAGMA foreign_keys=ON")
            # If a product defect created a cycle, preserve its evidence rather
            # than attempting broad cleanup. Only remove our empty fixture.
            occupied = db.execute(
                "SELECT 1 FROM account_validation_cycles WHERE customer_account_id=?", (account_id,),
            ).fetchone()
            if not occupied:
                db.execute("DELETE FROM entry_memberships WHERE customer_account_id=?", (account_id,))
                db.execute("DELETE FROM entry_accounts WHERE customer_account_id=?", (account_id,))
            else:
                print(f"Preserved test account with unexpected cycle for diagnosis: {account_id}", flush=True)
