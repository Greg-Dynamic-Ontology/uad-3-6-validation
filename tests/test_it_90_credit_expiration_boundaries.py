"""IT-90. Check availability for existing grants with recorded 90-day deadlines.

Grant issuance under a rolling offer is specified separately in IT-90R1S1.
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import account_cycle_validation as cycles


@pytest.mark.parametrize("offset,active", [
    (timedelta(days=90, microseconds=-1), 5),
    (timedelta(days=90), 0),
    (timedelta(days=90, seconds=1), 0),
    (timedelta(days=3653), 0),
], ids=["before", "at", "after", "ten-years"])
def test_introductory_deadline_preserves_purchased_credits(tmp_path, monkeypatch, offset, active):
    issued = datetime(2028, 1, 1, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(cycles, "now", lambda: issued)
    store = CustomerValidationStore(tmp_path / "expiry.sqlite3")
    cycles.CycleStore(store).initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES ('acct', 'Expiry Test', 1)")
        db.executemany("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)", [
            ("intro", "acct", "signup:test", 5), ("paid", "acct", "payment", 10),
        ])
        repo = cycles.CreditRepository(db)
        repo.record(kind="introductory_credits_granted", customer_account_id="acct",
                    lot_id="intro", quantity=7, expires_at="2028-03-31T12:00:00+00:00")
        for cycle in ("first", "second"):
            repo.record(event_type="validation_credit_consumed", customer_account_id="acct",
                        validation_credit_lot_id="intro", quantity=1, validation_cycle_id=cycle)
        repo.record(kind="purchased_credits_issued", customer_account_id="acct",
                    lot_id="paid", payment_id="payment", quantity=10)
        before = db.total_changes
        monkeypatch.setattr(cycles, "now", lambda: issued + offset)
        balance = cycles.account_credit_balance(db, "acct")
        assert balance.purchased == 10
        assert balance.complimentary == active
        assert balance.expired_complimentary == 5 - active
        assert balance.available == 10 + active
        if not active:
            assert cycles._select_credit_lot(db, "acct")[0] == "paid"
        assert db.total_changes == before
