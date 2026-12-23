"""IT-96R1S4. Abandon a covered resubmission after its acceptance commit."""
import json
import os
import subprocess
import sys

from app.adapters.customer_validation_store import CustomerValidationStore as Store
from app.services import account_cycle_validation as cycles
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase, snapshot,
)
from tests.test_it_92_r1_s2_an_acknowledgement_is_lost_after_sqlite_commits import submit


STOPPED = 75
KEY = "covered-resubmission-96"


def stop_during_resubmission(entitlement_id):
    # Child only. Execution begins after the running attempt is durable.
    cycles.current_coverage = lambda: os._exit(STOPPED)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    report = manifest.parent / json.loads(manifest.read_text(encoding="utf-8-sig"))["report_path"]
    original = report.read_text(encoding="utf-8-sig")
    revised = original.replace("241 Rapid Creek Ln", "241 Rapid Creek Lane", 1)
    assert revised != original
    cycles.submit_new_cycle(
        account_id=ACCOUNT_ID, actor_id=USER_ID, package_name=report.name,
        content=revised.encode(), request_key=KEY, entitlement_id=entitlement_id,
    )
    raise AssertionError("Covered worker never reached execution")


def test_never_restore_an_extra_credit_for_an_interrupted_covered_resubmission(purchase, tmp_path):
    assert purchase.capture(purchase.prepare()).is_success
    path = purchase.store.path
    assert path.parent == tmp_path.resolve()
    with purchase.store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)", (ACCOUNT_ID, USER_ID))
    initial = submit()
    paid = snapshot(path)
    grant, = paid["cv_validation_entitlements"]
    assert grant[2] == initial
    result, = paid["cv_results"]
    assert result[1] == initial
    issuance, debit = paid["cv_credit_history"]
    assert json.loads(issuance[1])["quantity"] == 500
    assert json.loads(debit[1])["event_type"] == "validation_credit_consumed"

    child = subprocess.run(
        [sys.executable, "-c", f"from {__name__} import stop_during_resubmission; "
         "import sys; stop_during_resubmission(sys.argv[1])", grant[0]],
        cwd=cycles.ROOT, env=dict(os.environ, UAD_CUSTOMER_STORE=str(path)),
        capture_output=True, text=True, timeout=60,
    )
    assert child.returncode == STOPPED, child.stderr
    interrupted = snapshot(path)
    (attempt_id, cycle_id, _), = [
        row for row in interrupted["cv_attempts"] if json.loads(row[-1])["state"] == "running"
    ]
    assert any(row[1] == KEY and row[-1] == cycle_id for row in interrupted["cv_requests"])
    assert interrupted["cv_results"] == paid["cv_results"]
    assert interrupted["cv_credit_history"] == paid["cv_credit_history"]
    assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 499

    for attempt in range(2):
        cycles.recover_abandoned_attempt(
            store=Store(path), account_id=ACCOUNT_ID, attempt_id=attempt_id,
            confirm_abandoned=lambda candidate: candidate == attempt_id and child.returncode == STOPPED,
        )
        after = snapshot(path)
        for table in ("cv_validation_entitlements", "cv_credit_lots", "cv_credit_history", "cv_results"):
            assert after[table] == paid[table]
        assert cycles.CycleStore(Store(path)).available_credits(ACCOUNT_ID) == 499
        recovered, = [json.loads(doc) for key, _, doc in after["cv_attempts"] if key == attempt_id]
        assert recovered["state"] == "failed", "Abandoned covered attempt still blocks the entitlement"
        if attempt == 0:
            resolved = after
        else:
            assert after == resolved
