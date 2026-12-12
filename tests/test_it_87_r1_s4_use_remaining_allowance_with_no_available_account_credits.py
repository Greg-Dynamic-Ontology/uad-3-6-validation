"""IT-87R1S4: the last credit buys a report allowance usable at zero balance."""

from hashlib import sha256
import json

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


def test_it_87_r1_s4_use_remaining_allowance_with_no_available_account_credits(
    tmp_path, monkeypatch
):
    path = tmp_path / "it87-r1-s4.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-s4-account"
    actor = "it87-s4-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-s4-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("s4-lot", account, "s4-test-payment", 1))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-s4-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    original = report.read_bytes().decode("utf-8-sig")
    params = {"customer_account_id": account}
    assert ledger.available_credits(account) == 1
    original_debit = None
    attempts = set()
    entitlement_id = None
    client = TestClient(main.app)
    try:
        for before in range(2):
            # Change the submitted bytes without changing the appraisal or property.
            xml = original + f"\n<!-- IT87 revision {before} -->"
            payload = dict(**params, package_name=report.name, xml_text=xml)
            if before:
                assert cycles.CycleStore().available_credits(account) == 0
                payload["entitlement_id"] = entitlement_id
            response = client.post(
                "/validation-cycles", params=params, json=payload,
                headers={"Idempotency-Key": f"it87-s4-{before}"},
            )
            assert response.status_code in (200, 201), response.text
            cycle = response.json()["validation_cycle_id"]
            saved = client.get(f"/validation-cycles/{cycle}", params=params)
            assert saved.status_code == 200, saved.text
            detail = saved.json()
            result = detail["current_result"]
            assert result is not None, "Expected an actionable result"
            attempt = result["validation_attempt_id"]
            assert attempt and attempt not in attempts
            attempts.add(attempt)
            run = engine.get_run(result["validation_run_id"])
            assert run is not None and run.processing_status == "completed"
            assert run.schema_assessment.schema_valid is True
            assert run.source_sha256 == sha256(xml.encode()).hexdigest()

            assert ledger.available_credits(account) == 0, (
                f"IT-87R1S4: expected just the original debit after attempt {before + 1}"
            )
            with store.connection() as db:
                grants = db.execute(
                    "SELECT entitlement_id, policy_id FROM cv_validation_entitlements "
                    "WHERE account_id=? AND reversed_at IS NULL", (account,)
                ).fetchall()
                events = [json.loads(row[0]) for row in db.execute(
                    "SELECT document FROM cv_credit_history")]
            assert len(grants) == 1 and grants[0]["policy_id"] == "IT-87"
            if before == 0:
                entitlement_id = grants[0]["entitlement_id"]
                assert entitlement_id
            assert grants[0]["entitlement_id"] == entitlement_id
            debits = [e for e in events if e["event_type"] == "validation_credit_consumed"]
            assert len(debits) == 1 and debits[0]["quantity"] == 1
            assert debits[0]["customer_account_id"] == account

            if before == 0:
                original_debit = debits[0]
            else:
                assert debits[0] == original_debit, "The initial debit must remain unchanged"

            usage = detail.get("entitlement")
            assert isinstance(usage, dict), (
                f"IT-87R1S4: cycle detail lacks entitlement usage after {before + 1} "
                f"completed validation(s). Expected {10 - before} remaining."
            )
            assert usage["entitlement_id"] == entitlement_id
            completed = usage["completed_count"]
            remaining = usage["remaining_included_validations"]
            assert type(completed) is int and type(remaining) is int
            assert (completed, remaining) == (before + 1, 10 - before)
    finally:
        client.close()

    assert len(attempts) == 2
    assert cycles.CycleStore().available_credits(account) == 0
