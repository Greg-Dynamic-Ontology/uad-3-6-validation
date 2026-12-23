"""IT-97R7S1: Allow authorized actions for the appraisal reviewer."""
import json

import pytest

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("action", [
    "read_report", "inspect_findings", "compare_cycle_results", "identify_validation_history_issues",
])
def test_allow_authorized_actions_for_the_appraisal_reviewer(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    cycles = CycleStore()
    store = cycles.store
    assert store.path.parent == tmp_path.resolve()
    cycles.initialize()
    with store.connection() as db:
        # Replace the signed-in fixture user's billing role with reviewer only.
        assert db.execute("UPDATE entry_memberships SET role='reviewer' WHERE user_account_id=? "
                          "AND customer_account_id=?", (USER_ID, ACCOUNT_ID)).rowcount == 1
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraisal_reviewer', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        state = "passed-and-closed"
        db.execute("INSERT INTO account_validation_cycles VALUES ('report-a', ?, ?)", (ACCOUNT_ID, state))
        db.execute("INSERT INTO cv_cycles VALUES ('report-a', ?)", (json.dumps({
            "state": state, "current_validation_result_id": "result-2",
        }),))
        for n in (1, 2):
            result_id = f"result-{n}"
            result = {
                "validation_result_id": result_id, "validation_run_id": f"run-{n}",
                "validation_submission_id": f"submission-{n}", "validation_attempt_id": f"attempt-{n}",
                "validation_run": {}, "schema": {"version": "3.6"}, "constraint_sets": [],
                "findings": [{"message": "Missing city"}] if n == 1 else [], "passed": n == 2,
            }
            db.execute("INSERT INTO cv_results VALUES (?, 'report-a', ?, ?)",
                       (result_id, f"run-{n}", json.dumps(result)))
            db.execute("INSERT INTO cv_result_reviewers VALUES (?, ?)", (result_id, USER_ID))

    def check():
        return billing_client.post(
            "/account/permissions/check",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            json={"customer_account_id": ACCOUNT_ID, "validation_cycle_id": "report-a", "action": action},
        )

    response = check()
    assert response.status_code == 200, response.text
    assert response.json()["allowed"] is True

    # Leave the persona and reviewer role intact to isolate assignment revocation.
    with store.connection() as db:
        assert db.execute("DELETE FROM cv_result_reviewers WHERE result_id='result-1' "
                          "AND user_account_id=?", (USER_ID,)).rowcount == 1
    expected = 200 if action in ("read_report", "inspect_findings") else 403
    assert check().status_code == expected

    with store.connection() as db:
        assert db.execute("DELETE FROM cv_result_reviewers WHERE result_id='result-2' "
                          "AND user_account_id=?", (USER_ID,)).rowcount == 1
    assert check().status_code == 403
