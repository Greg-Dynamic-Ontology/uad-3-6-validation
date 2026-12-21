"""IT-94R2S1. Probe publication while a real purchase commit is still outstanding."""
from contextlib import contextmanager
import json
import sqlite3
from unittest.mock import Mock

from app.adapters.customer_validation_store import CustomerValidationStore as Store
from app.services import validation_credits as credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase, snapshot,
)


def test_never_publish_from_an_open_financial_transaction(purchase, monkeypatch):
    order = purchase.prepare()
    path = purchase.store.path
    baseline = snapshot(path)
    assert "cv_credit_history" not in baseline
    destination = Mock()
    denied = []
    original = Store.connection

    def check_publisher():
        progress = credits.recover_credit_provenance(
            store=Store(path), graph=destination, customer_account_id=ACCOUNT_ID,
            operator_id="operator94", authorize=lambda actor, owner: (
                actor == "operator94" and owner == ACCOUNT_ID),
        )
        assert progress["total"] == progress["pending"] == progress["synchronized"] == 0
        assert not destination.mock_calls

    def reject_commit(action, operation, *args):
        if action == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT":
            denied.append(operation)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    @contextmanager
    def connection(store):
        with original(store) as db:
            yield db
            if store.path != path or not db.in_transaction:
                return
            row = db.execute("SELECT document FROM cv_credit_history").fetchone()
            if row is None:
                return
            issuance = json.loads(row[0])
            assert issuance["kind"] == "purchased_credits_issued"
            assert issuance["purchase_id"] == order["purchase_id"]
            assert db.execute("SELECT count(*) FROM cv_credit_lots").fetchone()[0] == 1
            assert snapshot(path) == baseline
            check_publisher()
            db.set_authorizer(reject_commit)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "connection", connection)
        try:
            response = purchase.capture(order)
        except sqlite3.DatabaseError:
            pass
        else:
            assert not response.is_success

    assert denied == ["COMMIT"]
    assert snapshot(path) == baseline
    check_publisher()
