"""IT-87R1S5: hold the last execution open and redeliver its lifecycle result."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock
import pytest
from hashlib import sha256
import json

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


def test_it_87_r1_s5_protect_the_final_included_validation_from_duplicate_or_concurrent_use(
    tmp_path, monkeypatch
):
    path = tmp_path / "it87-r1-s5.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-s5-account"
    actor = "it87-s5-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-s5-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("s5-lot", account, "s5-test-payment", 2))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-s5-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    original = report.read_bytes().decode("utf-8-sig")
    params = {"customer_account_id": account}
    assert ledger.available_credits(account) == 2

    def submit(key, revision, grant=None):
        payload = dict(**params, package_name=report.name,
                       xml_text=original + f"\n<!-- revision {revision} -->")
        if grant:
            payload["entitlement_id"] = grant
        client = TestClient(main.app)
        try:
            return client.post("/validation-cycles", params=params, json=payload,
                               headers={"Idempotency-Key": key})
        finally:
            client.close()

    def accepted(response):
        assert response.status_code in (200, 201), response.text
        return response.json()["validation_cycle_id"]

    def snapshot():
        with store.connection() as db:
            return {
                table: tuple(tuple(row) for row in db.execute(
                    f"SELECT * FROM {table} ORDER BY rowid"
                ))
                for table in ("cv_attempts", "cv_results", "cv_credit_history",
                              "cv_validation_entitlements", "cv_credit_lots")
            }

    grant = None
    for index in range(10):
        cycle = accepted(submit(f"setup-{index}", index, grant))
        usage = ledger.detail(cycle, account)["entitlement"]
        if not index:
            grant = usage["entitlement_id"]
            assert grant
        assert usage["entitlement_id"] == grant
        assert usage["completed_count"] == index + 1
    assert usage["remaining_included_validations"] == 1
    assert ledger.available_credits(account) == 1
    assert len(snapshot()["cv_attempts"]) == 10

    entered, release = Event(), Event()
    validate = engine.validate

    def pause(*args, **kwargs):
        entered.set()
        if not release.wait(60):
            raise TimeoutError("Final validation was not released")
        return validate(*args, **kwargs)

    spy = Mock(side_effect=pause)
    monkeypatch.setattr(engine, "validate", spy)
    lifecycle = cycles.lifecycle
    first = Mock(wraps=lifecycle.apply_first_actionable_validation_result)
    corrected = Mock(wraps=lifecycle.apply_corrected_actionable_validation_result)
    monkeypatch.setattr(lifecycle, "apply_first_actionable_validation_result", first)
    monkeypatch.setattr(lifecycle, "apply_corrected_actionable_validation_result", corrected)

    with ThreadPoolExecutor(max_workers=3) as pool:
        winner = pool.submit(submit, "final", 10, grant)
        try:
            assert entered.wait(30), "Final authorized attempt did not reach validation"
            pending = snapshot()
            assert len(pending["cv_attempts"]) == 11
            assert len(pending["cv_results"]) == 10
            competing = pool.submit(submit, "different", 11, grant)
            retry = pool.submit(submit, "final", 10, grant)
            assert competing.result(timeout=20).status_code == 409
            retry_cycle = accepted(retry.result(timeout=20))
            assert snapshot() == pending, "Competing request or retry changed paid state"
        finally:
            release.set()
        cycle = accepted(winner.result(timeout=90))

    assert cycle == retry_cycle
    detail = ledger.detail(cycle, account)
    result = detail["current_result"]
    usage = detail["entitlement"]
    assert usage["entitlement_id"] == grant
    assert usage["completed_count"] == 11
    assert usage["remaining_included_validations"] == 0
    assert result["validation_attempt_id"] == pending["cv_attempts"][-1][0]
    run = engine.get_run(result["validation_run_id"])
    assert run.processing_status == "completed"
    assert run.source_sha256 == sha256((original + "\n<!-- revision 10 -->").encode()).hexdigest()
    done = snapshot()
    assert len(done["cv_results"]) == len(done["cv_attempts"]) == 11
    assert len(done["cv_validation_entitlements"]) == 1
    debits = [json.loads(row[-1]) for row in done["cv_credit_history"]]
    assert sum(e["quantity"] for e in debits if e["event_type"] == "validation_credit_consumed") == 1
    assert ledger.available_credits(account) == 1
    assert accepted(submit("final", 10, grant)) == cycle
    assert submit("different", 11, grant).status_code == 409
    assert snapshot() == done
    assert spy.call_count == 1

    # Deliver the same completion again on a fresh connection. Reuse the
    # actual result object and lifecycle branch, never rerun the engine.
    assert first.call_count + corrected.call_count == 1
    handler = first if first.called else corrected
    completed = handler.call_args.args[1]
    assert completed.validation_result_id == result["validation_result_id"]
    try:
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            repo = cycles.Repository(db, cycle)
            if first.called:
                first(cycle, completed, cycles.now, repo, repo)
            else:
                corrected(cycle, completed, repo, repo)
    except ValueError as error:
        pytest.fail(f"IT-87R1S5: duplicate completion did not resolve idempotently: {error}")
    assert snapshot() == done
    after = cycles.CycleStore().detail(cycle, account)
    assert after["entitlement"] == usage
    assert after["current_result"] == result
    assert after["credit_lifecycle_events"] == detail["credit_lifecycle_events"]
    assert spy.call_count == 1
