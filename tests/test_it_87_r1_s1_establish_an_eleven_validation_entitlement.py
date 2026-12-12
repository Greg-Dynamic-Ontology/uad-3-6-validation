"""IT-87R1S1. One paid authorization creates one durable report entitlement.

Proposed persistence contract: cv_validation_entitlements has one row per
entitlement, with the initial cycle as its link to the report and submission.
Limits describe the original grant, independent of subsequent usage.
"""

from hashlib import sha256
import json
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


def test_it_87_r1_s1_establish_an_eleven_validation_entitlement(tmp_path, monkeypatch):
    path = tmp_path / "it87.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-account"
    actor = "it87-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-identity", "IT87 Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        # A spare credit makes an accidental second debit observable.
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("it87-lot", account, "it87-test-payment", 2))
    assert ledger.available_credits(account) == 2
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-identity"})
    report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    xml = report.read_bytes().decode("utf-8-sig")
    payload = dict(customer_account_id=account, package_name=report.name, xml_text=xml)

    def snapshot():
        # Read committed state through another connection, including at engine entry.
        with store.connection() as db:
            history = [json.loads(row[0]) for row in db.execute(
                "SELECT document FROM cv_credit_history ORDER BY rowid")]
            debits = [event for event in history
                      if event["event_type"] == "validation_credit_consumed"]
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='cv_validation_entitlements'").fetchone()
            grants = [dict(row) for row in db.execute(
                "SELECT * FROM cv_validation_entitlements")] if exists else []
        return ledger.available_credits(account), debits, grants

    at_start = []
    runs = []
    service = ValidationService()
    validate = service.validate

    def observe(*args, **kwargs):
        at_start.append(snapshot())
        run = validate(*args, **kwargs)
        runs.append(run)
        return run

    monkeypatch.setattr(service, "validate", Mock(side_effect=observe))
    monkeypatch.setattr(cycles, "validation_service", service)
    # IT-76 covers GraphDB startup separately. Exercise the account API in process.
    client = TestClient(main.app)
    try:
        def authorize():
            response = client.post("/validation-cycles",
                                   params={"customer_account_id": account},
                                   headers={"Idempotency-Key": "it87-first-authorization"},
                                   json=payload)
            assert response.status_code in (200, 201), response.text
            return response.json()["validation_cycle_id"]

        cycle_id = authorize()
        first = snapshot()
        assert authorize() == cycle_id
        retry = snapshot()
    finally:
        client.close()

    assert service.validate.call_count == 1
    result = ledger.detail(cycle_id, account)["current_result"]
    assert result is not None
    run, = runs
    assert run.schema_assessment.schema_valid is True
    assert run.source_sha256 == sha256(xml.encode("utf-8")).hexdigest()
    for balance, debits, _ in (at_start[0], first, retry):
        assert balance == 1
        assert len(debits) == 1
        assert debits[0]["customer_account_id"] == account
        assert debits[0]["quantity"] == 1
    assert retry[1] == first[1]
    identities = []
    for stage, (_, _, grants) in zip(
        ("execution start", "completion", "retry"), (at_start[0], first, retry)
    ):
        assert len(grants) == 1, (
            f"IT-87R1S1: expected one durable entitlement at {stage}, found {len(grants)}"
        )
        grant = grants[0]
        assert grant["entitlement_id"]
        identities.append(grant["entitlement_id"])
        assert grant["account_id"] == account
        assert grant["initial_cycle_id"] == cycle_id
        assert grant["policy_id"] == "IT-87"
        assert grant["initial_validation_limit"] == 1
        assert grant["resubmission_limit"] == 10
        assert grant["initial_validation_limit"] + grant["resubmission_limit"] == 11
    assert len(set(identities)) == 1
