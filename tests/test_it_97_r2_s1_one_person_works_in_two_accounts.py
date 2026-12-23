"""IT-97R2S1: One person works in two accounts."""

import json

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_one_person_works_in_two_accounts(billing_client, tmp_path):
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    CycleStore(store).initialize()
    account_b = "review-account"
    with store.connection() as db:
        db.execute("UPDATE entry_memberships SET role='validator' WHERE user_account_id=?",
                   (USER_ID,))
        db.execute("INSERT INTO entry_accounts VALUES (?, 'Account B', 1)", (account_b,))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'reviewer', 1)",
                   (account_b, USER_ID))
        db.executemany("INSERT INTO persona_assignments VALUES (?, ?, ?, 1)", [
            (USER_ID, "appraiser", ACCOUNT_ID),
            (USER_ID, "appraisal_reviewer", account_b),
        ])

        for cycle_id in ("cycle-b", "unassigned"):
            result_id = "assigned-result-b" if cycle_id == "cycle-b" else "private-result"
            cycle = {"state": "passed-and-closed", "current_validation_result_id": result_id}
            result = {
                "validation_result_id": result_id, "validation_submission_id": "submission-b",
                "validation_attempt_id": "attempt-b", "validation_run_id": cycle_id,
                "validation_run": {}, "schema": {"version": "3.6"},
                "constraint_sets": [], "findings": [], "passed": True,
            }
            db.execute("INSERT INTO account_validation_cycles VALUES (?, ?, ?)",
                       (cycle_id, account_b, cycle["state"]))
            db.execute("INSERT INTO cv_cycles VALUES (?, ?)", (cycle_id, json.dumps(cycle)))
            db.execute("INSERT INTO cv_results VALUES (?, ?, ?, ?)",
                       (result_id, cycle_id, cycle_id, json.dumps(result)))
        db.execute("INSERT INTO cv_result_reviewers VALUES (?, ?)", ("assigned-result-b", USER_ID))

    before = store.cycles_for_account(account_b)
    denied = billing_client.get("/validation/", params={
        "customer_account_id": account_b, "validation_cycle_id": "unassigned",
    })
    assert denied.status_code == 404
    assert "private-result" not in denied.text
    accounts = billing_client.get("/account/context").json()["accounts"]
    assert {a["customer_account_id"]: a["can_validate"] for a in accounts} == {
        ACCOUNT_ID: True, account_b: False,
    }
    review = billing_client.get("/validation/", params={
        "customer_account_id": account_b, "validation_cycle_id": "cycle-b",
    })
    submission = billing_client.post(
        "/validation-cycles", params={"customer_account_id": account_b},
        json={"customer_account_id": account_b, "package_name": "report.xml",
              "xml_text": "<REPORT/>"},
    )
    assert submission.status_code == 403, submission.text
    assert store.cycles_for_account(account_b) == before
    assert review.status_code == 200, review.text
    assert "assigned-result-b" in review.text
