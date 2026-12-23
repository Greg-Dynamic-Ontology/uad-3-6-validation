"""IT-97R13S1: Authorize assigned IT-96 attempts without executing recovery."""
import json

import pytest

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "inspect_overdue_attempt", "check_worker_activity", "recover_committed_result",
    "recover_confirmed_abandonment", "refer_payment_discrepancy",
])
def test_allow_authorized_actions_for_the_validation_operator(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    cycles = CycleStore()
    store = cycles.store
    assert store.path.parent == tmp_path.resolve()
    cycles.initialize()
    grant = "test:attempt:attempt-a:validation_recovery"
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'validation_operator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)",
                   (USER_ID, ACCOUNT_ID, grant))
        # Same account and cycle, but only attempt A is assigned.
        db.execute("INSERT INTO account_validation_cycles VALUES ('cycle-a', ?, 'open')", (ACCOUNT_ID,))
        db.execute("INSERT INTO cv_cycles VALUES ('cycle-a', ?)", (json.dumps({"state": "open"}),))
        for attempt in ("attempt-a", "attempt-b"):
            db.execute("INSERT INTO cv_attempts VALUES (?, 'cycle-a', ?)", (attempt, json.dumps({
                "validation_attempt_id": attempt, "validation_cycle_id": "cycle-a",
                "state": "running", "started_at": "2025-01-01T00:00:00+00:00",
            })))
    assert not store.accounts_for_user(USER_ID)

    def check(attempt_id):
        return billing_client.post(
            "/account/permissions/check",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            json={"customer_account_id": ACCOUNT_ID, "validation_attempt_id": attempt_id, "action": action},
        )

    before = business_state(store)
    response = check("attempt-a")
    assert response.status_code == 200, response.text
    assert response.json() == {"allowed": True}
    assert check("attempt-b").status_code == 403
    assert business_state(store) == before

    with store.connection() as db:
        changed = db.execute("""UPDATE account_permission_grants SET active=0
            WHERE user_account_id=? AND customer_account_id=? AND permission=?""",
            (USER_ID, ACCOUNT_ID, grant))
        assert changed.rowcount == 1
    assert check("attempt-a").status_code == 403
