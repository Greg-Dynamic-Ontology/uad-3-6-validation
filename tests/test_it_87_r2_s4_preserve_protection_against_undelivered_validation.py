"""IT-87R2S4: IT-68R6S2/S3 compensation, failure evidence and safe retry."""

from hashlib import sha256
import json
from unittest.mock import Mock

import pytest
import re

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


@pytest.mark.parametrize("included", [False, True], ids=["initial-paid", "included-correction"])
def test_it_87_r2_s4_preserve_protection_against_undelivered_validation(
    tmp_path, monkeypatch, included
):
    path = tmp_path / "it87-r2s4.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-r2s4-account"
    actor = "it87-r2s4-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-r2s4-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("r2s4-lot", account, "r2s4-test-payment", 1))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-r2s4-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    content = report.read_bytes()
    assert sha256(content).hexdigest() == case["report_sha256"], "Passing fixture changed"
    original = content.decode("utf-8-sig")
    def submit(key, xml, grant=None):
        payload = dict(customer_account_id=account, package_name=report.name, xml_text=xml)
        if grant:
            payload["entitlement_id"] = grant
        return client.post("/validation-cycles", params={"customer_account_id": account},
                           headers={"Idempotency-Key": key}, json=payload)

    def events():
        with store.connection() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT document FROM cv_credit_history ORDER BY event_id")]

    client = TestClient(main.app)
    try:
        grant = None
        if included:
            draft, count = re.subn(
                r"<AppraisalReportEffectiveDate>[^<]+</AppraisalReportEffectiveDate>",
                "", original,
            )
            assert count == 1
            initial = submit("initial", draft)
            assert initial.status_code == 201, initial.text
            first_id = initial.json()["validation_cycle_id"]
            before = ledger.detail(first_id, account)
            assert before["cycle"]["state"] == "open"
            assert before["current_result"]["actionable"]
            grant = before["entitlement"]["entitlement_id"]
            assert grant and before["entitlement"]["completed_count"] == 1
            assert before["entitlement"]["remaining_included_validations"] == 10
            initial_events = events()

        balances_at_start = []

        def outage(*args, **kwargs):
            balances_at_start.append(ledger.available_credits(account))
            raise RuntimeError("controlled engine outage")

        real_validate = engine.validate
        failed_engine = Mock(side_effect=outage)
        monkeypatch.setattr(engine, "validate", failed_engine)
        failed = submit("interrupted", original, grant)
        assert failed.status_code == 503, failed.text
        assert balances_at_start == [0]
        with store.connection() as db:
            cycle = db.execute(
                "SELECT cycle_id FROM cv_requests WHERE account_id=? AND request_key=?",
                (account, "interrupted"),
            ).fetchone()[0]
            grants = db.execute("SELECT * FROM cv_validation_entitlements").fetchall()
            assert len(grants) == 1
            assert db.execute("SELECT COUNT(*) FROM cv_results").fetchone()[0] == int(included)
        saved = ledger.detail(cycle, account)
        failures = [a for a in saved["attempts"] if a["state"] == "failed"]
        assert len(failures) == 1
        history = events()
        debits = [e for e in history if e["event_type"] == "validation_credit_consumed"]
        refunds = [e for e in history if e["event_type"] == "validation_credit_restored"]
        assert len(debits) == 1 and debits[0]["quantity"] == 1
        if included:
            assert cycle == first_id
            assert saved["cycle"]["state"] == "open"
            assert saved["current_result"] == before["current_result"]
            assert saved["entitlement"] == before["entitlement"]
            assert grants[0]["reversed_at"] is None
            assert history == initial_events and not refunds
        else:
            assert saved["cycle"]["state"] == "cancelled"
            assert saved["current_result"] is None
            assert grants[0]["reversed_at"]
            assert len(refunds) == 1 and refunds[0]["quantity"] == 1
            assert refunds[0]["validation_cycle_id"] == cycle
            assert refunds[0]["customer_account_id"] == account
            denied = submit("reuse-reversed", original, grants[0]["entitlement_id"])
            assert denied.status_code == 409

        assert ledger.available_credits(account) == int(not included)
        replay = submit("interrupted", original, grant)
        if replay.status_code in (200, 201):
            assert replay.json()["validation_cycle_id"] == cycle
        else:
            assert replay.status_code in (409, 503)
        assert failed_engine.call_count == 1
        assert events() == history
        assert ledger.available_credits(account) == int(not included)
        assert ledger.detail(cycle, account)["attempts"] == saved["attempts"]

        if included:
            # A distinct authorized retry can still use the released place.
            monkeypatch.setattr(engine, "validate", real_validate)
            resumed = submit("recovered", original, grant)
            assert resumed.status_code in (200, 201), resumed.text
            assert resumed.json()["validation_cycle_id"] == cycle
            recovered = ledger.detail(cycle, account)
            assert recovered["entitlement"]["completed_count"] == 2
            assert recovered["entitlement"]["remaining_included_validations"] == 9
            assert recovered["current_result"]["passed"]
            assert events() == history
            assert ledger.available_credits(account) == 0

            # IT-68R6S3 requires a durable reason tied to this failed attempt.
            attempt = failures[0]
            reasons = [attempt.get(k) for k in ("failure_reason", "reason", "error_code")]
            reasons.extend(event.get("reason") or event.get("failure_reason")
                           for event in saved["history"]
                           if event.get("validation_attempt_id") == attempt["validation_attempt_id"])
            problems = []
            if not any(isinstance(value, str) and value.strip() for value in reasons):
                problems.append("no durable failure reason linked to the included attempt")
            if "credit was restored" in failed.json()["detail"].lower():
                problems.append("response claims a credit was restored although no refund occurred")
            assert not problems, "IT-87R2S4: " + "; ".join(problems)
    finally:
        client.close()
