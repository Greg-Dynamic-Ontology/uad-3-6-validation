"""IT-81R3S3. One retained submission must produce one paid execution."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime, timezone
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import account_cycle_validation as cycles, validation
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize(
    "concurrent,second_key",
    [
        pytest.param(True, "resume-a", id="concurrent-same-key"),
        pytest.param(True, "resume-b", id="concurrent-distinct-keys"),
        pytest.param(False, "resume-b", id="completed-retry-new-key"),
    ],
)
def test_it_81_r3_s3_prevent_duplicate_resumption_effects(
    billing_client, tmp_path, monkeypatch, concurrent, second_key,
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
        headers={"Idempotency-Key": "it81-r3-s3-upload"},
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

    # A second debit must be financially possible for this test to detect it.
    quantity = 2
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

    schema = Mock(wraps=validation.validate_uad36_xml_bytes)
    evaluate = Mock(wraps=validation.evaluate_required_data)
    calls = Mock()
    calls.attach_mock(schema, "schema")
    calls.attach_mock(evaluate, "evaluate")
    monkeypatch.setattr(validation, "validate_uad36_xml_bytes", schema)
    monkeypatch.setattr(validation, "evaluate_required_data", evaluate)

    url = f"/pending-submissions/{target}/resume"

    def resume(request_key, gate=None):
        if gate is not None:
            gate.wait(timeout=15)
        return billing_client.post(
            url, params=account, json=account,
            headers={"Idempotency-Key": request_key},
        )

    keys = ("resume-a", second_key)
    if concurrent:
        gate = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(resume, k, gate) for k in keys]
            responses = [future.result(timeout=180) for future in futures]
    else:
        responses = [resume(k) for k in keys]

    def evidence():
        with store.connection() as db:
            db.execute("BEGIN")
            return {
                name: [tuple(r) for r in db.execute(f"SELECT * FROM {name} ORDER BY rowid")]
                for name in (
                    "cv_cycles", "cv_attempts", "cv_results", "cv_submissions",
                    "cv_validation_entitlements", "cv_credit_lots", "cv_credit_history",
                    "cv_pending_submissions",
                )
            }

    saved = evidence()
    statuses = [r.status_code for r in responses]
    assert any(code in (200, 201) for code in statuses), (
        f"IT-81R3S3: no completed resumption returned, HTTP {statuses}"
    )
    for table in ("cv_cycles", "cv_submissions", "cv_attempts", "cv_results",
                  "cv_validation_entitlements"):
        assert len(saved[table]) == 1, f"IT-81R3S3: expected one row in {table}"
    cycle_id = saved["cv_cycles"][0][0]
    assert cycle_id
    for table in ("cv_attempts", "cv_results", "cv_submissions"):
        assert saved[table][0][1] == cycle_id
    assert saved["cv_submissions"][0][3] == expected
    assert json.loads(saved["cv_attempts"][0][2])["state"] == "completed"
    history = [json.loads(row[1]) for row in saved["cv_credit_history"]]
    assert len(history) == 2, "Expected the grant and exactly one debit, without compensation"
    grant, debit = history
    assert grant["kind"] == kind
    assert debit["event_type"] == "validation_credit_consumed"
    assert debit["quantity"] == 1 and debit["customer_account_id"] == ACCOUNT_ID
    assert debit["validation_cycle_id"] == cycle_id
    assert ledger.available_credits(ACCOUNT_ID) == quantity - 1

    def recorded_result():
        view = billing_client.get(f"/validation-cycles/{cycle_id}", params=account)
        assert view.status_code == 200
        detail = view.json()
        usage = detail["entitlement"]
        assert usage["policy_id"] == "IT-87"
        assert usage["completed_count"] == 1
        assert usage["remaining_included_validations"] == 10
        result = detail["current_result"]
        assert result["pending_submission_id"] == target
        assert result["validation_run_id"] == saved["cv_results"][0][2]
        assert result["validation_run"]["source_sha256"] == digest
        assert result["passed"] is True
        return result

    first_result = recorded_result()
    # Retry each submitted key after completion, including the losing request.
    retries = [resume(k) for k in keys]
    assert evidence() == saved, "Retries changed the execution, retention or financial records"
    assert recorded_result() == first_result
    assert ledger.available_credits(ACCOUNT_ID) == quantity - 1
    schema.assert_called_once()
    assert schema.call_args.kwargs["xml_bytes"] == expected
    evaluate.assert_called_once()
    assert [c[0] for c in calls.mock_calls] == ["schema", "evaluate"]

    for index, response in enumerate(responses + retries):
        allowed = (200, 201, 202) if concurrent and index < 2 else (200, 201)
        assert response.status_code in allowed, (
            f"IT-81R3S3: duplicate requests must identify the same accepted execution. "
            f"Initial HTTP {statuses}, completed retries {[r.status_code for r in retries]}"
        )
        assert response.json()["validation_cycle_id"] == cycle_id
        assert response.json()["customer_account_id"] == ACCOUNT_ID
