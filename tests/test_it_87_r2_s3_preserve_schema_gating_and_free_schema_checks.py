"""IT-87R2S3: a schema-rejected revision preserves paid usage and credits."""

from hashlib import sha256
import json
from unittest.mock import Mock

from app.services import validation

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


def test_it_87_r2_s3_preserve_schema_gating_and_free_schema_checks(
    tmp_path, monkeypatch
):
    path = tmp_path / "it87-r2s3.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-r2s3-account"
    actor = "it87-r2s3-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-r2s3-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("r2s3-lot", account, "r2s3-test-payment", 1))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-r2s3-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    content = report.read_bytes()
    assert sha256(content).hexdigest() == case["report_sha256"], "Passing fixture changed"
    original = content.decode("utf-8-sig")
    # Insert one forbidden element without modifying subject identity.
    end = original.rindex("</")
    revision = original[:end] + "<UnexpectedIT87Element/>" + original[end:]
    data = revision.encode("utf-8")
    reference = validation.validate_uad36_xml_bytes(package_name=report.name, xml_bytes=data)
    assert reference.well_formed and not reference.schema_valid and reference.findings
    expected = [item.model_dump(mode="json") for item in reference.findings]

    params = {"customer_account_id": account}
    client = TestClient(main.app)

    def submit(xml, key, **link):
        response = client.post(
            "/validation-cycles", params=params,
            json=dict(**params, package_name=report.name, xml_text=xml, **link),
            headers={"Idempotency-Key": key},
        )
        assert response.status_code in (200, 201), response.text
        return response.json()["validation_cycle_id"]

    def read(cycle):
        response = client.get(f"/validation-cycles/{cycle}", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    def finances():
        with store.connection() as db:
            return tuple(tuple(row) for row in db.execute(
                "SELECT * FROM cv_credit_history ORDER BY event_id"
            ))

    try:
        evaluator = Mock(wraps=validation.evaluate_required_data)
        monkeypatch.setattr(validation, "evaluate_required_data", evaluator)
        initial = submit(original, "initial")
        before = read(initial)
        assert before["current_result"]["passed"] is True
        assert evaluator.called, "Setup must exercise the monitored data evaluator"
        evaluator.reset_mock()
        usage = before["entitlement"]
        assert usage["policy_id"] == "IT-87"
        assert usage["completed_count"] == 1
        assert usage["remaining_included_validations"] == 10
        assert ledger.available_credits(account) == 0
        history = finances()
        assert history

        cycle = submit(revision, "schema-rejected", entitlement_id=usage["entitlement_id"])
        saved = read(cycle)
        result = saved["current_result"]
        run = result["validation_run"]
        assert run["source_sha256"] == sha256(data).hexdigest()
        assert run["schema"]["well_formed"] is True
        assert run["schema"]["schema_valid"] is False
        assert run["schema"]["findings"] == expected
        assert run["passed"] is False and result["passed"] is False
        assert run["data_validation_stage"] == "NOT_RUN_SCHEMA_GATE"
        evaluator.assert_not_called()
        assert run["coverage"]["evaluated_rule_ids"] == []
        assert run["coverage"]["complete"] is False
        assert run["findings"] == []
        assert result["findings"] == expected
        assert ledger.available_credits(account) == 0
        assert finances() == history
        after = saved["entitlement"]
        assert after["entitlement_id"] == usage["entitlement_id"]
        counts = (after["completed_count"], after["remaining_included_validations"])
        assert counts == (1, 10), (
            "IT-87R2S3: a free schema rejection must leave one paid validation "
            f"completed and ten remaining. Received {counts}."
        )
        assert read(initial)["entitlement"] == usage
    finally:
        client.close()
