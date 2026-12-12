"""IT-87R2S2: actionable findings consume one place and permit further work."""

from hashlib import sha256
import json
import re

import pytest

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


@pytest.mark.parametrize("strategy", ["at the end of preparation", "during report preparation"])
def test_it_87_r2_s2_support_validation_at_completion_or_during_preparation(
    tmp_path, monkeypatch, strategy
):
    path = tmp_path / "it87-r2s2.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-r2s2-account"
    actor = "it87-r2s2-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-r2s2-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("r2s2-lot", account, "r2s2-test-payment", 1))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-r2s2-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    content = report.read_bytes()
    assert sha256(content).hexdigest() == case["report_sha256"], "Passing fixture changed"
    original = content.decode("utf-8-sig")
    def omit(xml, field):
        changed, count = re.subn(fr"<{field}[^>]*>.*?</{field}>", "", xml, flags=re.S)
        assert count == 1, f"Expected one {field} in the controlled report"
        return changed

    date = "AppraisalReportEffectiveDate"
    summary = "ValuationReconciliationSummaryCommentDescription"
    unfinished = omit(original, date)
    # End-of-preparation correction versus an intermediate, still unfinished draft.
    if strategy == "at the end of preparation":
        versions = [(unfinished, {"UAD1257": date}), (original, {})]
    else:
        versions = [
            (omit(unfinished, summary), {"UAD1257": date, "UAD1266": summary}),
            (unfinished, {"UAD1257": date}),
            (original, {}),
        ]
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
        assert ledger.available_credits(account) == 1
        grant = None
        attempts = set()
        for index, (xml, expected) in enumerate(versions, 1):
            link = {} if index == 1 else {"entitlement_id": grant}
            cycle = submit(xml, f"revision-{index}", **link)
            detail = read(cycle)
            result = detail["current_result"]
            assert result and result["actionable"]
            attempt = result["validation_attempt_id"]
            assert attempt and attempt not in attempts
            attempts.add(attempt)
            run = engine.get_run(result["validation_run_id"])
            assert run.source_sha256 == sha256(xml.encode()).hexdigest()
            assert run.schema_assessment.schema_valid is True
            assert run.processing_status == "completed" and run.coverage.complete
            assert result["passed"] == (not expected)
            assert run.passed == result["passed"]
            for rule, field in expected.items():
                actual = [f for f in run.findings if f.rule_id == rule]
                assert actual, f"Missing governed finding {rule} for {field}"
                assert any(field in f.data_location and f.finding for f in actual)
            assert result["findings"] == [
                f.model_dump(mode="json") for f in run.findings
            ], "Customer must receive the actual data findings"
            if "UAD1266" not in expected:
                assert all(f.rule_id != "UAD1266" for f in run.findings)

            usage = detail["entitlement"]
            if index == 1:
                grant = usage["entitlement_id"]
                assert grant
                debit_history = finances()
                assert debit_history
            assert usage["entitlement_id"] == grant
            assert usage["completed_count"] == index
            assert usage["remaining_included_validations"] == 11 - index
            assert ledger.available_credits(account) == 0
            assert finances() == debit_history
    finally:
        client.close()
