"""IT-81R3S4. An earlier offer to resume does not reserve a credit."""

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


def test_it_81_r3_s4_recheck_credits_when_resumption_is_requested(
    billing_client, tmp_path, monkeypatch, page,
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
        headers={"Idempotency-Key": "it81-r3-s4-upload"},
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

    original_pending = tuple(row)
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

    # Keep this page open while a separate paid cycle consumes the last credit.
    view = billing_client.get("/validation/", params=account)
    assert view.status_code == 200
    page.route("**/*", lambda route: route.abort())
    page.set_content(view.text)
    offer = page.get_by_test_id("resume-pending-submission")
    expect(offer).to_have_count(1)
    expect(offer).to_be_visible()
    expect(offer).to_be_enabled()
    expect(offer).to_have_attribute("data-pending-submission-id", target)
    offer.click()
    confirm = page.locator("[data-confirm-resume]")
    expect(confirm).to_be_visible()
    expect(confirm).to_have_attribute("data-confirm-resume", target)
    assert ledger.available_credits(ACCOUNT_ID) == 1

    end = original.rindex("</")
    other_xml = original[:end] + "<!-- independent paid upload -->" + original[end:]
    paid = billing_client.post(
        "/validation-cycles", params=account,
        headers={"Idempotency-Key": "it81-r3-s4-other-cycle"},
        json={**account, "package_name": "other.xml", "xml_text": other_xml},
    )
    assert paid.status_code in (200, 201)
    cycle_id = paid.json()["validation_cycle_id"]
    recorded = billing_client.get(f"/validation-cycles/{cycle_id}", params=account)
    assert recorded.status_code == 200
    result = recorded.json()["current_result"]
    assert result["passed"] is True
    assert result["validation_run"]["source_sha256"] == sha256(other_xml.encode()).hexdigest()
    assert ledger.available_credits(ACCOUNT_ID) == 0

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
    assert before["cv_pending_submissions"] == [original_pending]
    assert len(before["cv_cycles"]) == len(before["cv_attempts"]) == 1
    assert len(before["cv_credit_history"]) == 2
    debit = json.loads(before["cv_credit_history"][-1][1])
    assert debit["event_type"] == "validation_credit_consumed"
    assert debit["validation_cycle_id"] == cycle_id and debit["quantity"] == 1

    # Send the ID from the stale confirmation without refreshing the offer.
    expect(confirm).to_be_enabled()
    pending_id = confirm.get_attribute("data-confirm-resume")
    validate = Mock(wraps=cycles.validation_service.validate)
    monkeypatch.setattr(cycles.validation_service, "validate", validate)
    response = billing_client.post(
        f"/pending-submissions/{pending_id}/resume", params=account, json=account,
        headers={"Idempotency-Key": "it81-r3-s4-resume"},
    )
    assert response.status_code == 402, (
        f"IT-81R3S4: expected insufficient credits, got HTTP {response.status_code}"
    )
    assert "credit" in response.json()["detail"].lower()
    assert "validation_cycle_id" not in response.json()
    validate.assert_not_called()
    assert ledger.available_credits(ACCOUNT_ID) == 0
    assert snapshot() == before, "Denied resumption changed execution, credit or pending records"
    with store.connection() as db:
        assert not db.execute("SELECT 1 FROM cv_credit_lots WHERE remaining < 0").fetchone()
        saved, = db.execute("SELECT * FROM cv_pending_submissions").fetchall()
        assert saved["status"] == "pending"
        assert datetime.fromisoformat(saved["retention_deadline"]) > clock
        aad = json.dumps(
            [ACCOUNT_ID, target, digest, saved["retention_deadline"]], separators=(",", ":"),
        ).encode()
        assert AESGCM(key).decrypt(saved["nonce"], saved["ciphertext"], aad) == expected
