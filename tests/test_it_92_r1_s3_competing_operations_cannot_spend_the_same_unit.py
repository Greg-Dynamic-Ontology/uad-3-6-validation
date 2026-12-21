"""IT-92R1S3: race a refund and a validation at the SQLite write lock."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from threading import Barrier, Event, local

import pytest

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore as Store
from app.services import account_cycle_validation as cycles, validation_credits as credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase, snapshot,
)
from tests.test_it_92_r1_s2_an_acknowledgement_is_lost_after_sqlite_commits import submit


@pytest.mark.parametrize("first", ["refund", "validation"])
def test_competing_operations_cannot_spend_the_same_unit(purchase, monkeypatch, first):
    monkeypatch.setattr(main.app.state, "configuration_file", cycles.ROOT / "config/configuration.ttl")
    p = purchase
    order = p.prepare()
    assert p.capture(order).is_success
    with p.store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)", (ACCOUNT_ID, USER_ID))
        lot, = db.execute("SELECT lot_id FROM cv_credit_lots").fetchone()

    def refund(quantity, key):
        return credits.request_credit_refund(
            store=Store(p.store.path), customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
            purchase_id=order["purchase_id"], lot_id=lot, quantity=quantity,
            idempotency_key=key, provider=p.provider,
        )

    assert refund(499, "initial-hold")["status"] == "held"
    assert cycles.CycleStore(p.store).available_credits(ACCOUNT_ID) == 1
    dispatch = p.provider.request_refund
    dispatch.reset_mock()
    dispatch.return_value = {"refund_id": "last-credit-refund"}
    before = snapshot(p.store.path)
    gate = Barrier(2, timeout=15)
    locked, competing = Event(), Event()
    worker = local()
    original = Store.connection

    class Connection:
        """Coordinate only the first business transaction, leaving SQLite in charge."""
        initializing = False

        def __init__(self, db):
            self.db = db

        def __getattr__(self, name):
            return getattr(self.db, name)

        def executescript(self, sql):
            self.initializing = True
            return self.db.executescript(sql)

        def execute(self, sql, *args):
            if (self.initializing or not getattr(worker, "waiting", False)
                    or sql.strip().upper() != "BEGIN IMMEDIATE"):
                return self.db.execute(sql, *args)
            worker.waiting = False
            gate.wait()
            if worker.name == first:
                cursor = self.db.execute(sql, *args)
                locked.set()
                assert competing.wait(15)
                return cursor
            assert locked.wait(15)
            competing.set()
            return self.db.execute(sql, *args)

    @contextmanager
    def coordinated(store):
        with original(store) as db:
            yield Connection(db)

    def compete(name):
        worker.name, worker.waiting = name, True
        if name == "refund":
            try:
                return refund(1, "last-credit")
            except ValueError as exc:
                assert "only 0 are eligible" in str(exc)
                return None
        try:
            return submit()
        except PermissionError as exc:
            assert "no available validation credits" in str(exc)
            return None

    with monkeypatch.context() as patch:
        patch.setattr(Store, "connection", coordinated)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = {name: pool.submit(compete, name) for name in ("refund", "validation")}
            results = {name: job.result(timeout=90) for name, job in jobs.items()}

    assert competing.is_set()
    assert [name for name, outcome in results.items() if outcome] == [first]
    after = snapshot(p.store.path)
    history = after["cv_credit_history"]
    assert history[:-1] == before["cv_credit_history"]
    event = json.loads(history[-1][1])
    assert event["quantity"] == 1 and event["customer_account_id"] == ACCOUNT_ID
    if first == "refund":
        assert results["refund"]["status"] == "held"
        assert event["kind"] == "refund_credits_held" and event["lot_id"] == lot
        dispatch.assert_called_once_with(payment_id=order["payment_id"], amount_cents=420,
                                         currency="USD", idempotency_key="last-credit")
        assert len(after["credit_refunds"]) == 2
        for table in ("cv_requests", "cv_cycles", "cv_attempts", "cv_validation_entitlements"):
            assert not after.get(table)
    else:
        assert event["event_type"] == "validation_credit_consumed"
        assert event["validation_cycle_id"] == results["validation"]
        assert event["validation_credit_lot_id"] == lot
        dispatch.assert_not_called()
        assert after["credit_refunds"] == before["credit_refunds"]
    assert after["cv_credit_lots"] == [(lot, ACCOUNT_ID, order["payment_id"], 0)]
    assert cycles.CycleStore(Store(p.store.path)).available_credits(ACCOUNT_ID) == 0
    issuance, hold, final = [json.loads(doc) for _, doc in history]
    assert issuance["quantity"] - hold["quantity"] - final["quantity"] == 0
