"""IT-96R1S1. Restore one paid validation only after the original process exits."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sqlite3
import subprocess
import sys
from threading import Barrier

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore as Store
from app.services import account_cycle_validation as cycles
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase, snapshot,
)
from tests import test_it_92_r1_s2_an_acknowledgement_is_lost_after_sqlite_commits as crash


def test_recover_a_confirmed_abandoned_attempt_with_no_actionable_result(purchase, tmp_path):
    order = purchase.prepare()
    assert purchase.capture(order).is_success
    path = purchase.store.path
    assert path.parent == tmp_path.resolve()
    with purchase.store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)", (ACCOUNT_ID, USER_ID))

    child = subprocess.run(
        [sys.executable, "-c", f"from {crash.__name__} import lose_response; lose_response()"],
        cwd=cycles.ROOT, env=dict(os.environ, UAD_CUSTOMER_STORE=str(path)),
        capture_output=True, text=True, timeout=60,
    )
    assert child.returncode == crash.LOST_ACK, child.stderr
    before = snapshot(path)
    (attempt_id, cycle_id, document), = before["cv_attempts"]
    assert json.loads(document)["state"] == "running"
    assert before["cv_requests"][0][-1] == cycle_id and not before.get("cv_results")
    with purchase.store.connection() as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(cv_validation_entitlements)")]
    reversal = columns.index("reversed_at")
    entitlement, = before["cv_validation_entitlements"]
    assert entitlement[2] == cycle_id and entitlement[reversal] is None
    issuance, debit = before["cv_credit_history"]
    assert json.loads(issuance[1])["quantity"] == 500
    spent = json.loads(debit[1])
    assert spent["event_type"] == "validation_credit_consumed"
    assert spent["validation_cycle_id"] == cycle_id and spent["quantity"] == 1
    assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 499

    recover = getattr(cycles, "recover_abandoned_attempt", None)
    assert callable(recover), "IT-96R1S1: missing recovery for a confirmed abandoned attempt"

    def confirmed(candidate):
        return candidate == attempt_id and child.returncode == crash.LOST_ACK

    def resume():
        recover(store=Store(path), account_id=ACCOUNT_ID, attempt_id=attempt_id,
                confirm_abandoned=confirmed)

    # Interrupt the failed-state write. No part of the compensation may survive.
    with purchase.store.connection() as db:
        db.execute("""
            CREATE TRIGGER interrupt_recovery BEFORE UPDATE ON cv_attempts
            WHEN json_extract(NEW.document, '$.state')='failed'
            BEGIN SELECT RAISE(ABORT, 'interrupted recovery'); END
        """)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="interrupted recovery"):
            resume()
        assert snapshot(path) == before
    finally:
        with purchase.store.connection() as db:
            db.execute("DROP TRIGGER interrupt_recovery")

    gate = Barrier(2, timeout=15)

    def worker():
        gate.wait()
        resume()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        for future in futures:
            future.result(timeout=30)

    after = snapshot(path)
    assert after["cv_requests"] == before["cv_requests"] and not after.get("cv_results")
    (key, owner_cycle, document), = after["cv_attempts"]
    assert (key, owner_cycle, json.loads(document)["state"]) == (attempt_id, cycle_id, "failed")
    assert after["account_validation_cycles"] == [(cycle_id, ACCOUNT_ID, "cancelled")]
    assert json.loads(after["cv_cycles"][0][1])["state"] == "cancelled"
    reversed_grant, = after["cv_validation_entitlements"]
    assert reversed_grant[reversal]
    assert [i for i, pair in enumerate(zip(entitlement, reversed_grant)) if pair[0] != pair[1]] == [reversal]
    original, charge, restoration = after["cv_credit_history"]
    assert (original, charge) == (issuance, debit)
    restored = json.loads(restoration[1])
    assert restored["event_type"] == "validation_credit_restored"
    for field in ("customer_account_id", "validation_cycle_id", "validation_credit_lot_id", "quantity"):
        assert restored[field] == spent[field]
    assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 500
    resume()
    assert snapshot(path) == after
