"""IT-98R6S5. Offline evidence review only. All references are synthetic."""
import json
import socket

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services.merchant_payouts import record_production_verification


@pytest.mark.parametrize("missing", [
    {"refund"}, {"payout"}, {"refund", "payout"},
], ids=["missing-refund", "missing-payout", "missing-both"])
def test_separate_sandbox_results_from_production_evidence(tmp_path, monkeypatch, missing):
    def offline(*args, **kwargs):
        pytest.fail("Evidence review must not contact Stripe")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    store = CustomerValidationStore(tmp_path / "review.sqlite3")
    scope = dict(merchant_environment="production", merchant_account_id="acct_Synthetic98")
    approval = dict(**scope, procedure_id="review98", procedure_type="IT-98",
                    approved_by="synthetic-reviewer", status="approved", purchase_id="order98",
                    payout_id="po_Review98", refund_request_key="live98", sandbox_result="GREEN")
    purchase = dict(**scope, purchase_id="order98", customer_account_id="account98",
                    checkout_id="cs_live_Synthetic98", status="pending",
                    accepted_quote=dict(quantity=100, price_cents=50000, currency="USD",
                                        catalog_version="synthetic"))
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES ('account98', 'Synthetic', 1)")
        entry._initialize_purchases(db)
        entry._initialize_payment_issuances(db)
        db.execute("CREATE TABLE production_verification_approvals "
                   "(procedure_id TEXT PRIMARY KEY, document TEXT NOT NULL)")
        db.execute("INSERT INTO production_verification_approvals VALUES (?, ?)",
                   ("review98", json.dumps(approval)))
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   ("order98", "account98", json.dumps(purchase)))
        entry._issue_captured_payment(db, purchase, dict(
            **scope, payment_id="pi_Review98", event_id="evt_Review98",
            amount_cents=50000, currency="USD", status="captured",
        ))
        db.execute("""CREATE TABLE merchant_payouts (
            environment TEXT, merchant TEXT, payout_id TEXT, document TEXT,
            PRIMARY KEY(environment, merchant, payout_id))""")
        db.execute("""CREATE TABLE credit_refunds (
            account_id TEXT, request_key TEXT, document TEXT, PRIMARY KEY(account_id, request_key))""")
        # Matching references in the rehearsal must never satisfy a missing live stage.
        for mode, key in [("sandbox", "test98"), ("production", "live98")]:
            if mode == "sandbox" or "payout" not in missing:
                payout = dict(scope, merchant_environment=mode, payout_id="po_Review98",
                              payout_status="paid", reconciliation_status="reconciled",
                              purchase_ids=["order98"], currency="USD", payout_cents=48000,
                              difference_cents=0, destination_id="ba_Review98")
                db.execute("INSERT INTO merchant_payouts VALUES (?, ?, ?, ?)",
                           (mode, scope["merchant_account_id"], "po_Review98", json.dumps(payout)))
            if mode == "sandbox" or "refund" not in missing:
                refund = dict(scope, merchant_environment=mode, idempotency_key=key,
                              customer_account_id="account98", purchase_id="order98",
                              payment_id="pi_Review98", status="completed", refund_id="re_" + key,
                              provider_event_id="evt_" + key, completed_at="2026-01-01T00:00:00Z",
                              quantity=1, amount_cents=500, currency="USD")
                db.execute("INSERT INTO credit_refunds VALUES (?, ?, ?)",
                           ("account98", key, json.dumps(refund)))

    record_production_verification(store, procedure_id="review98")
    with store.connection() as db:
        (document,), = db.execute(
            "SELECT document FROM production_verification_reports WHERE procedure_id='review98'"
        ).fetchall()
    report = json.loads(document)
    stages = report["stages"]
    assert stages["capture"] == "captured" and stages["credit"] == "issued"
    assert report["production_ready"] is False
    expected = {"refund": "completed", "payout": "paid"}
    expected.update(dict.fromkeys(missing, "pending"))
    assert {stage: stages.get(stage) for stage in expected} == expected
    assert report.get("result") == "INCOMPLETE"
