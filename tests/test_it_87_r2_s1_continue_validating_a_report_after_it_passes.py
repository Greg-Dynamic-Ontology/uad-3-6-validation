"""IT-87R2S1: a passing cycle closes while its paid allowance continues."""

from hashlib import sha256
import json

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


def test_it_87_r2_s1_continue_validating_a_report_after_it_passes(
    tmp_path, monkeypatch
):
    path = tmp_path / "it87-r1-r2s1.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-r2s1-account"
    actor = "it87-r2s1-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-r2s1-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("r2s1-lot", account, "r2s1-test-payment", 1))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-r2s1-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    content = report.read_bytes()
    assert sha256(content).hexdigest() == case["report_sha256"], "Passing fixture changed"
    original = content.decode("utf-8-sig")
    # Revise a non-subject address in the controlled report.
    revised = original.replace("241 Rapid Creek Ln", "241 Rapid Creek Lane", 1)
    assert revised != original and "123 Falling Tree Ct" in revised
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
        first = submit(original, "initial")
        before = read(first)
        passed = before["current_result"]
        assert passed and passed["actionable"] and passed["passed"], (
            "SETUP: the controlled report must actually pass before testing a successor"
        )
        assert before["cycle"]["state"] == "passed-and-closed"
        assert before["history"] and before["attempts"] and before["submissions"]
        usage = before["entitlement"]
        grant = usage["entitlement_id"]
        assert grant and usage["policy_id"] == "IT-87"
        assert usage["completed_count"] == 1
        assert usage["remaining_included_validations"] == 10
        assert ledger.available_credits(account) == 0
        initial_history = finances()
        assert initial_history

        second = submit(revised, "revision", entitlement_id=grant)
        assert second != first, "IT-87R2S1: a closed cycle must not be reused"
        successor = read(second)
        result = successor["current_result"]
        assert result and result["actionable"]
        for field in ("validation_submission_id", "validation_attempt_id",
                      "validation_run_id", "validation_result_id"):
            assert result[field] and result[field] != passed[field]
        run = engine.get_run(result["validation_run_id"])
        assert run.processing_status == "completed"
        assert run.source_sha256 == sha256(revised.encode()).hexdigest()
        assert run.schema_assessment.schema_valid is True
        assert successor["entitlement"]["entitlement_id"] == grant
        assert successor["entitlement"]["completed_count"] == 2
        assert successor["entitlement"]["remaining_included_validations"] == 9
        assert ledger.available_credits(account) == 0
        assert finances() == initial_history
        with store.connection() as db:
            links = db.execute(
                "SELECT cycle_id FROM cv_entitled_cycles WHERE entitlement_id=?", (grant,)
            ).fetchall()
            assert sorted(row[0] for row in links) == sorted([first, second])
            assert db.execute("SELECT COUNT(*) FROM cv_validation_entitlements").fetchone()[0] == 1

        # Live allowance usage changes. The original cycle's evidence must not.
        after = read(first)
        for field in ("cycle", "current_result", "history", "credit_lifecycle_events",
                      "submissions", "attempts"):
            assert after[field] == before[field], f"IT-87R2S1: original {field} changed"
    finally:
        client.close()
