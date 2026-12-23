"""IT-97R1S4: Keep automated recovery separate from human staff."""

import os
import subprocess
import sys

from app.services import account_cycle_validation as cycles
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase,
)
from tests import test_it_92_r1_s2_an_acknowledgement_is_lost_after_sqlite_commits as crash


def test_keep_automated_recovery_separate_from_human_staff(purchase, tmp_path):
    order = purchase.prepare()
    assert purchase.capture(order).is_success
    store = purchase.store
    assert store.path.parent == tmp_path.resolve()
    with store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)",
                   (ACCOUNT_ID, USER_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'validation_operator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))

    # Reproduce IT-96's stopped worker against this isolated account only.
    child = subprocess.run(
        [sys.executable, "-c", f"from {crash.__name__} import lose_response; lose_response()"],
        cwd=cycles.ROOT, env=dict(os.environ, UAD_CUSTOMER_STORE=str(store.path)),
        capture_output=True, text=True, timeout=60,
    )
    assert child.returncode == crash.LOST_ACK, child.stderr
    with store.connection() as db:
        (attempt_id,) = db.execute("SELECT attempt_id FROM cv_attempts").fetchone()
        last_event = db.execute("SELECT COALESCE(MAX(event_id), 0) FROM entry_audit").fetchone()[0]

    assert cycles.recover_abandoned_attempt(
        store=store, account_id=ACCOUNT_ID, attempt_id=attempt_id,
        confirm_abandoned=lambda candidate: candidate == attempt_id,
    ) == "restored"

    with store.connection() as db:
        actors = db.execute(
            """SELECT actor_id FROM entry_audit WHERE event_id > ?
               AND customer_account_id = ? AND event_type = 'validation_attempt_recovered'""",
            (last_event, ACCOUNT_ID),
        ).fetchall()
        assert [row[0] for row in actors] == ["service:scheduled_recovery"], (
            "IT-97R1S4 requires a recovery audit event attributed to the service"
        )
        service_id = actors[0][0]
        assert service_id != USER_ID
        assert not db.execute(
            "SELECT 1 FROM entry_memberships WHERE user_account_id=? AND active=1",
            (service_id,),
        ).fetchone()
    assert not store.list_persona_assignments(service_id)
