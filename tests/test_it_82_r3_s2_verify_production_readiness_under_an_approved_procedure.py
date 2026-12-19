"""IT-82R3S2. Offline contract for recording an approved procedure's results.

All approvals and financial evidence are synthetic, isolated in tmp_path.
No real procedure is authorized or executed. The proposed internal recorder
reads durable evidence by procedure ID. It must never initiate money movement.
"""
import json
import socket

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import merchant_payouts


PROCEDURE = "synthetic-procedure-82"
MERCHANT = "acct_Synthetic82"
PURCHASE = "synthetic-order-82"
PAYOUT = "po_Synthetic82"
ACCOUNT = "synthetic-account-82"


@pytest.mark.parametrize("case", ["complete", "pending", "failed", "browser_only", "unapproved"])
def test_verify_production_readiness_under_an_approved_procedure(case, tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        raise AssertionError("Readiness reporting must never contact a provider")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    path = tmp_path / "synthetic-readiness.sqlite3"
    store = CustomerValidationStore(path)
    assert store.path == path.resolve()
    scope = dict(merchant_environment="production", merchant_account_id=MERCHANT)
    captured = case != "browser_only"
    purchase = dict(**scope, purchase_id=PURCHASE, customer_account_id=ACCOUNT,
                    checkout_id="cs_Synthetic82", status="pending", browser_return="success",
                    accepted_quote=dict(quantity=100, price_cents=50000, currency="USD",
                                        catalog_version="synthetic"))
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)", (ACCOUNT, "Synthetic only"))
        entry._initialize_purchases(db)
        entry._initialize_payment_issuances(db)
        db.execute("CREATE TABLE production_verification_approvals "
                   "(procedure_id TEXT PRIMARY KEY, document TEXT NOT NULL)")
        if case != "unapproved":
            approval = dict(**scope, procedure_id=PROCEDURE, approved_by="synthetic-operator",
                            status="approved", purchase_id=PURCHASE, payout_id=PAYOUT)
            db.execute("INSERT INTO production_verification_approvals VALUES (?, ?)",
                       (PROCEDURE, json.dumps(approval)))
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   (PURCHASE, ACCOUNT, json.dumps(purchase)))
        db.execute("""CREATE TABLE merchant_payouts (
            environment TEXT, merchant TEXT, payout_id TEXT, document TEXT,
            PRIMARY KEY (environment, merchant, payout_id))""")
        if captured:
            entry._issue_captured_payment(db, purchase, dict(
                **scope, payment_id="pi_Synthetic82", event_id="evt_Synthetic82",
                amount_cents=50000, currency="USD", status="captured",
            ))
            status = case if case in ("pending", "failed") else "paid"
            payout = dict(**scope, payout_id=PAYOUT, payout_status=status,
                          reconciliation_status="reconciled" if status == "paid" else "needs_review",
                          purchase_ids=[PURCHASE] if status == "paid" else [],
                          currency="USD", payout_cents=48000, destination_id="ba_Synthetic82")
            db.execute("INSERT INTO merchant_payouts VALUES (?, ?, ?, ?)",
                       ("production", MERCHANT, PAYOUT, json.dumps(payout)))

    def snapshot():
        with CustomerValidationStore(path).connection() as db:
            return {table: list(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid")))
                    for table in ("credit_purchases", "payment_credit_issuances",
                                  "cv_credit_lots", "cv_credit_history", "merchant_payouts")}

    before = snapshot()
    assert len(before["payment_credit_issuances"]) == int(captured)
    record = getattr(merchant_payouts, "record_production_verification", None)
    assert callable(record), "IT-82R3S2 needs an approved-procedure evidence recorder"
    if case == "unapproved":
        with pytest.raises(PermissionError):
            record(store, procedure_id=PROCEDURE)
    else:
        record(store, procedure_id=PROCEDURE)
    assert snapshot() == before
    with CustomerValidationStore(path).connection() as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='production_verification_reports'").fetchone()
        reports = [json.loads(row[0]) for row in db.execute(
            "SELECT document FROM production_verification_reports")] if exists else []
    if case == "unapproved":
        assert not reports
        return
    assert len(reports) == 1
    report = reports[0]
    assert report["procedure_id"] == PROCEDURE and report["environment"] == "production"
    assert report["purchase_id"] == PURCHASE and report["merchant_account_id"] == MERCHANT
    assert report["checkout_id"] == purchase["checkout_id"]
    assert report["payment_id"] == ("pi_Synthetic82" if captured else None)
    assert report["payout_id"] == (PAYOUT if captured else None)
    assert report["stages"] == {
        "checkout": "created", "capture": "captured" if captured else "pending",
        "credit": "issued" if captured else "not_issued",
        "payout": status if captured else "unverified",
    }
    assert report["production_ready"] is (case == "complete")
