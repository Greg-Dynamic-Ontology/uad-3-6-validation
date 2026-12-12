"""IT-87R1S3: exhaust a real allowance with another credit still available."""

from unittest.mock import Mock
from hashlib import sha256
import json

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


def test_it_87_r1_s3_reject_a_twelfth_included_validation_without_silently_charging(
    tmp_path, monkeypatch
):
    path = tmp_path / "it87-r1-s3.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-s3-account"
    actor = "it87-s3-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-s3-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("s3-lot", account, "s3-test-payment", 2))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-s3-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    original = report.read_bytes().decode("utf-8-sig")
    params = {"customer_account_id": account}
    assert ledger.available_credits(account) == 2
    validate = Mock(wraps=engine.validate)
    monkeypatch.setattr(engine, "validate", validate)

    def history():
        # Preserve the original grant and every linked cycle, including XML and events.
        with store.connection() as db:
            links = tuple(map(tuple, db.execute(
                "SELECT cycle_id FROM cv_entitled_cycles WHERE entitlement_id=? ORDER BY cycle_id",
                (entitlement_id,),
            )))
            grant = tuple(db.execute(
                "SELECT * FROM cv_validation_entitlements WHERE entitlement_id=?",
                (entitlement_id,),
            ).fetchone())
            records = {}
            for table in ("cv_cycles", "cv_submissions", "cv_attempts", "cv_results",
                          "cv_events", "cv_requests"):
                records[table] = tuple(map(tuple, db.execute(
                    f"SELECT * FROM {table} WHERE cycle_id IN "
                    "(SELECT cycle_id FROM cv_entitled_cycles WHERE entitlement_id=?) "
                    "ORDER BY rowid", (entitlement_id,),
                )))
            return links, grant, records

    def finances():
        with store.connection() as db:
            return tuple(tuple(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid")))
                         for table in ("cv_credit_history", "cv_credit_lots",
                                       "cv_validation_entitlements", "cv_attempts"))
    attempts = set()
    entitlement_id = None
    client = TestClient(main.app)
    try:
        for before in range(11):
            # Change the submitted bytes without changing the appraisal or property.
            xml = original + f"\n<!-- IT87 revision {before} -->"
            payload = dict(**params, package_name=report.name, xml_text=xml)
            if before:
                payload["entitlement_id"] = entitlement_id
            response = client.post(
                "/validation-cycles", params=params, json=payload,
                headers={"Idempotency-Key": f"it87-s3-{before}"},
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

            assert ledger.available_credits(account) == 1, (
                f"IT-87R1S3: expected just the original debit after attempt {before + 1}"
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

            usage = detail.get("entitlement")
            assert isinstance(usage, dict), (
                f"IT-87R1S3: cycle detail lacks entitlement usage after {before + 1} "
                f"completed validation(s). Expected {10 - before} remaining."
            )
            assert usage["entitlement_id"] == entitlement_id
            completed = usage["completed_count"]
            remaining = usage["remaining_included_validations"]
            assert type(completed) is int and type(remaining) is int
            assert (completed, remaining) == (before + 1, 10 - before)

        assert validate.call_count == 11
        original_history = history()
        original_finances = finances()
        payload["xml_text"] = original + "\n<!-- IT87 revision 11 -->"
        denied = client.post(
            "/validation-cycles", params=params, json=payload,
            headers={"Idempotency-Key": "it87-s3-included-12"},
        )
        assert validate.call_count == 11, "IT-87R1S3: twelfth included execution started"
        assert ledger.available_credits(account) == 1
        assert finances() == original_finances, "Unexpected debit, grant or attempt"
        assert history() == original_history, "Exhausted report history changed"
        assert denied.status_code == 409, denied.text
        message = denied.json()["detail"].casefold()
        assert "exhaust" in message and "paid" in message, message

        # A separate new-cycle request explicitly authorizes spending the spare
        # credit on the same XML. The refused request must never do this itself.
        paid_payload = {k: v for k, v in payload.items() if k != "entitlement_id"}
        paid = client.post(
            "/validation-cycles", params=params, json=paid_payload,
            headers={"Idempotency-Key": "it87-s3-new-paid-cycle"},
        )
        assert paid.status_code in (200, 201), paid.text
        new_cycle = paid.json()["validation_cycle_id"]
        assert (new_cycle,) not in original_history[0]
        saved = client.get(f"/validation-cycles/{new_cycle}", params=params)
        assert saved.status_code == 200, saved.text
        new_usage = saved.json()["entitlement"]
        assert new_usage["entitlement_id"] and new_usage["entitlement_id"] != entitlement_id
        assert new_usage["completed_count"] == 1
        assert new_usage["remaining_included_validations"] == 10
        assert validate.call_count == 12
        assert ledger.available_credits(account) == 0
        assert history() == original_history
    finally:
        client.close()
