"""IT-80R3S2. Apply the approved consumption order.

Proposed server setting UAD_CREDIT_CONSUMPTION_ORDER accepts purchased_first
or complimentary_first. Neither value establishes a production default.
Uses the IT-87 paid validation and retry path with committed IT-80 lot history.
"""
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


@pytest.mark.parametrize("policy,expected", [
    ("purchased_first", "paid-lot"),
    ("complimentary_first", "grant-lot"),
])
@pytest.mark.parametrize("first_lot", ["paid-lot", "grant-lot"])
def test_it_80_r3_s2_apply_approved_consumption_order(
    tmp_path, monkeypatch, policy, expected, first_lot
):
    path = tmp_path / "order.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setenv("UAD_CREDIT_CONSUMPTION_ORDER", policy)
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account, actor = "it80-account", "it80-validator"
    initial = {"paid-lot": 100, "grant-lot": 7}

    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it80-identity", "IT80 Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT80", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        history = cycles.CreditRepository(db)
        for lot in sorted(initial, key=lambda key: key != first_lot):
            source = "payment-80" if lot == "paid-lot" else f"signup:{actor}"
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                       (lot, account, source, initial[lot]))
            common = dict(customer_account_id=account, lot_id=lot, quantity=initial[lot])
            if lot == "paid-lot":
                history.record(kind="purchased_credits_issued", payment_id=source,
                               purchase_id="purchase-80", merchant_environment="sandbox",
                               catalog_version="test-v1", **common)
            else:
                history.record(kind="introductory_credits_granted", source="signup",
                               invitation_id=None, onboarding_event=source,
                               offer_version="test-offer-v1", **common)

    def snapshot():
        with store.connection() as db:
            lots = dict(db.execute(
                "SELECT lot_id, remaining FROM cv_credit_lots WHERE account_id=? ORDER BY rowid",
                (account,),
            ).fetchall())
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT document FROM cv_credit_history ORDER BY event_id"
            )]
            links = [tuple(row) for row in db.execute(
                "SELECT entitlement_id, initial_cycle_id, credit_lot_id "
                "FROM cv_validation_entitlements WHERE account_id=?", (account,),
            )]
        return lots, events, links

    before, issuance, links = snapshot()
    assert before == initial and next(iter(before)) == first_lot
    assert len(issuance) == 2 and not links
    assert ledger.available_credits(account) == 107
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it80-identity"})
    report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    payload = dict(customer_account_id=account, package_name=report.name,
                   xml_text=report.read_text(encoding="utf-8-sig"))
    service = ValidationService()
    validate = Mock(wraps=service.validate)
    monkeypatch.setattr(service, "validate", validate)
    monkeypatch.setattr(cycles, "validation_service", service)

    # As in IT-87R1S1, use the in-process API without live GraphDB startup.
    client = TestClient(main.app, follow_redirects=False)
    try:
        def submit():
            response = client.post(
                "/validation-cycles", params={"customer_account_id": account},
                headers={"Idempotency-Key": "it80-r3-s2-paid-validation"}, json=payload,
            )
            assert response.status_code in (200, 201), response.text
            return response.json()["validation_cycle_id"]

        cycle_id = submit()
        committed = snapshot()
        assert submit() == cycle_id
        assert snapshot() == committed, "Retry changed lots, history or entitlement"
    finally:
        client.close()

    assert validate.call_count == 1
    assert ledger.detail(cycle_id, account)["current_result"] is not None
    assert ledger.available_credits(account) == 106
    lots, events, links = committed
    assert events[:2] == issuance
    debits = [e for e in events if e.get("event_type") == "validation_credit_consumed"]
    assert len(debits) == 1
    debit = debits[0]
    assert debit["customer_account_id"] == account
    assert debit["actor_id"] == actor and debit["quantity"] == 1
    selected = debit["validation_credit_lot_id"]
    assert selected == expected, (
        f"IT-80R3S2: {policy} requires {expected}, but UAD debited {selected} "
        f"when {first_lot} was inserted first"
    )
    assert lots == {lot: count - int(lot == expected) for lot, count in initial.items()}
    assert len(links) == 1
    entitlement, linked_cycle, linked_lot = links[0]
    assert entitlement and linked_cycle == cycle_id and linked_lot == selected
