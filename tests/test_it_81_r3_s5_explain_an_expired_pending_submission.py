"""IT-81R3S5. A stale offer must never resume a different retained version."""

import re
import pytest
from datetime import timedelta
from datetime import datetime, timezone
from hashlib import sha256
import json
from unittest.mock import Mock

from playwright.sync_api import expect
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import account_cycle_validation as cycles
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("purged", [False, True], ids=["at-deadline", "after-removal"])
def test_it_81_r3_s5_explain_an_expired_pending_submission(
    billing_client, tmp_path, monkeypatch, page, purged,
):
    clock = datetime.now(timezone.utc)
    monkeypatch.setattr(cycles, "now", lambda: clock)
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.VALIDATOR.value))
    assert ledger.available_credits(ACCOUNT_ID) == 0
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    monkeypatch.setattr(main.app.state, "pending_submission_policy", {
        "enabled": True, "version": "it81-synthetic-v1", "retention_seconds": 3600,
        "max_report_bytes": 1024 * 1024, "max_account_bytes": 2 * 1024 * 1024,
    }, raising=False)
    key = AESGCM.generate_key(bit_length=256)
    monkeypatch.setattr(main.app.state, "pending_submission_key", key, raising=False)

    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    raw = report.read_bytes()
    assert sha256(raw).hexdigest() == case["report_sha256"]
    original = raw.decode("utf-8-sig")
    account = {"customer_account_id": ACCOUNT_ID}
    expected = original.encode("utf-8")
    digest = sha256(expected).hexdigest()
    upload = billing_client.post(
        "/validation-cycles", params=account,
        headers={"Idempotency-Key": "it81-r3-s5-upload"},
        json={**account, "package_name": report.name, "xml_text": original},
    )
    assert upload.status_code == 402
    assert upload.json()["status"] == "pending"
    target = upload.json()["pending_submission_id"]
    assert target
    with store.connection() as db:
        row, = db.execute("SELECT * FROM cv_pending_submissions").fetchall()
        assert row["pending_submission_id"] == target
        assert row["customer_account_id"] == ACCOUNT_ID and row["actor_id"] == USER_ID
        assert row["status"] == "pending" and row["content_sha256"] == digest
        assert datetime.fromisoformat(row["retention_deadline"]) > clock

    deadline = datetime.fromisoformat(row["retention_deadline"])
    # A newer version of the same appraisal is still eligible at the first deadline.
    clock += timedelta(minutes=10)
    end = original.rindex("</")
    revision = original[:end] + "<!-- later version -->" + original[end:]
    later = billing_client.post(
        "/validation-cycles", params=account,
        headers={"Idempotency-Key": "it81-r3-s5-later"},
        json={**account, "package_name": report.name, "xml_text": revision},
    )
    assert later.status_code == 402
    other = later.json()["pending_submission_id"]
    assert other and other != target
    assert datetime.fromisoformat(later.json()["retention_deadline"]) > deadline

    quantity = 1
    kind = "introductory_credits_granted"
    with store.connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("grant-81", ACCOUNT_ID, f"signup:{USER_ID}", quantity))
        cycles.CreditRepository(db).record(
            kind=kind, customer_account_id=ACCOUNT_ID, quantity=quantity,
            lot_id="grant-81", source="signup", invitation_id=None,
            onboarding_event=f"signup:{USER_ID}", offer_version="synthetic-grant-v1",
        )

    assert ledger.available_credits(ACCOUNT_ID) == quantity
    with store.connection() as db:
        assert not db.execute("SELECT 1 FROM cv_cycles").fetchone()

    def offer(identifier):
        return page.locator(f'[data-testid="resume-pending-submission"][data-pending-submission-id="{identifier}"]')

    # Serve the real page and forward its confirmation POST to the isolated app.
    responses = []

    def serve(route):
        request = route.request
        if request.resource_type == "document" and request.method == "GET":
            view = billing_client.get("/validation/", params=account)
            assert view.status_code == 200
            route.fulfill(status=200, content_type="text/html", body=view.text)
        elif request.method == "POST":
            path = f"/pending-submissions/{target}/resume"
            assert request.url == f"http://localhost{path}?customer_account_id={ACCOUNT_ID}"
            assert request.post_data_json == account
            response = billing_client.post(
                path, params=account, json=request.post_data_json,
                headers={"Idempotency-Key": request.headers["idempotency-key"],
                         "Origin": str(billing_client.base_url).rstrip("/")},
            )
            responses.append(response)
            route.fulfill(status=response.status_code, content_type="application/json",
                          body=response.content)
        else:
            route.abort()

    page.route("**/*", serve)
    page.goto(f"http://localhost/validation/?customer_account_id={ACCOUNT_ID}")
    expect(offer(other)).to_be_visible()
    offer(target).click()
    confirm = page.locator(f'[data-confirm-resume="{target}"]')
    expect(confirm).to_be_visible()
    assert not responses

    clock = deadline
    if purged:
        clock += timedelta(seconds=1)
        # Simulate completed retention cleanup only in the temporary test store.
        with store.connection() as db:
            assert db.execute(
                "DELETE FROM cv_pending_submissions WHERE pending_submission_id=? "
                "AND customer_account_id=? AND actor_id=? AND status='pending'",
                (target, ACCOUNT_ID, USER_ID),
            ).rowcount == 1

    assert ledger.available_credits(ACCOUNT_ID) == 1
    def snapshot():
        with store.connection() as db:
            db.execute("BEGIN")
            return {
                table: [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in (
                    "cv_credit_history", "cv_credit_lots", "cv_validation_entitlements",
                    "cv_cycles", "cv_attempts", "cv_results", "cv_submissions",
                    "cv_requests", "cv_pending_submissions",
                )
            }

    before = snapshot()
    def other_row():
        with store.connection() as db:
            return tuple(db.execute(
                "SELECT * FROM cv_pending_submissions WHERE pending_submission_id=?", (other,)
            ).fetchone())

    untouched = other_row()
    validate = Mock(wraps=cycles.validation_service.validate)
    monkeypatch.setattr(cycles.validation_service, "validate", validate)
    confirm.click()
    status = confirm.locator("..").get_by_role("status")
    expect(status).to_have_text(re.compile(r".+"), timeout=15000)
    assert len(responses) == 1
    response = responses[0]
    assert response.status_code in (404, 409, 410)
    assert "validation_cycle_id" not in response.json()
    validate.assert_not_called()
    assert ledger.available_credits(ACCOUNT_ID) == 1
    after = snapshot()
    for table in before:
        if table != "cv_pending_submissions":
            assert after[table] == before[table], f"Expired resumption changed {table}"
    assert other_row() == untouched
    message = status.inner_text()
    assert response.json()["detail"] in message
    assert re.search(r"new upload|upload.{0,40}(again|anew|new)|re-?upload", message, re.I), (
        "IT-81R3S5: tell the customer to upload the report again"
    )
    assert other not in message and original[:80] not in message
    page.reload()
    expect(offer(target)).to_have_count(0)
    expect(offer(other)).to_be_visible()
