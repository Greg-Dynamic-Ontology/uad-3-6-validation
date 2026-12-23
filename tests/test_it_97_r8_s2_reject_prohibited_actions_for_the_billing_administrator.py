"""IT-97R8S2: Reject prohibited actions for the billing administrator."""
import json

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.services.account_cycle_validation import CycleStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


ADMIN_ACTIONS = (
    "award_introductory_credits", "change_expiration_rules", "adjust_credit_ledger",
    "approve_refund", "issue_refund", "mark_provider_refund_complete",
)


@pytest.mark.parametrize("action", [
    *ADMIN_ACTIONS, "inspect_other_finances", "read_appraisal", "change_findings", "manage_users",
])
def test_reject_prohibited_actions_for_the_billing_administrator(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {
        "id": IDENTITY_ID, "email_verified": True, "email": "billing@example.org",
    })
    cycles = CycleStore()
    store = cycles.store
    assert store.path.parent == tmp_path.resolve()
    cycles.initialize()
    account, = store.accounts_for_user(USER_ID)
    assert account["customer_account_id"] == ACCOUNT_ID
    assert set(account["roles"]) == {CustomerAccountRole.BILLING_ADMINISTRATOR.value}
    with store.connection() as db:
        db.execute("INSERT INTO persona_assignments VALUES (?, 'billing_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_accounts VALUES ('other', 'Private customer', 1)")
        db.execute("INSERT INTO cv_credit_lots VALUES ('private-lot', 'other', 'private-payment', 37)")
        db.execute("INSERT INTO cv_credit_lots VALUES ('own-lot', ?, 'own-payment', 5)", (ACCOUNT_ID,))
        state = "passed-and-closed"
        db.execute("INSERT INTO account_validation_cycles VALUES ('report-a', ?, ?)", (ACCOUNT_ID, state))
        db.execute("INSERT INTO cv_cycles VALUES ('report-a', ?)", (json.dumps({
            "state": state, "current_validation_result_id": "private-result",
        }),))
        result = {
            "validation_result_id": "private-result", "validation_run_id": "run-a",
            "validation_submission_id": "submission-a", "validation_attempt_id": "attempt-a",
            "validation_run": {}, "schema": {"version": "3.6"}, "constraint_sets": [],
            "findings": [{"message": "Private appraisal warning", "severity": "warning"}], "passed": True,
        }
        db.execute("INSERT INTO cv_results VALUES ('private-result', 'report-a', 'run-a', ?)",
                   (json.dumps(result),))

    own = {"customer_account_id": ACCOUNT_ID}
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}

    def check(account_id, permission):
        return billing_client.post("/account/permissions/check", headers=headers,
                                   json={"customer_account_id": account_id, "action": permission})

    assert check(ACCOUNT_ID, "read_credit_balance").json()["allowed"] is True
    before = business_state(store)
    expected = {403}
    if action in ADMIN_ACTIONS:
        # R2S3 pattern: exercise the production guard without executing a financial operation.
        probe = FastAPI()

        @probe.post("/protected")
        def protected(request: Request):
            entry.require_account_permission(request, customer_account_id=ACCOUNT_ID, permission=action)
            pytest.fail("Billing administrator reached a protected operation")

        with TestClient(probe) as client:
            responses = [check(ACCOUNT_ID, action), client.post("/protected")]
    elif action == "inspect_other_finances":
        responses = [
            check("other", "read_credit_balance"),
            billing_client.get("/credit-packages", params={"customer_account_id": "other"}),
        ]
    elif action == "read_appraisal":
        expected.add(404)
        responses = [
            billing_client.get("/validation-cycles/report-a", params=own),
            billing_client.get("/validation-runs/run-a", params=own),
            billing_client.get("/validation/", params={**own, "validation_cycle_id": "report-a"}),
        ]
    elif action == "change_findings":
        expected.add(405)  # The cycle resource can be read-only.
        responses = [billing_client.patch("/validation-cycles/report-a", params=own, headers=headers,
                                          json={"findings": []})]
    else:
        responses = [billing_client.post("/account/invitations", headers=headers,
                                         json={**own, "recipient_email": "member@example.org"})]

    assert business_state(store) == before
    for response in responses:
        assert response.status_code in expected, response.text[:200]
        for marker in ("Private customer", "private-payment", "private-lot", "available-credit-balance",
                       "private-result", "Private appraisal warning"):
            assert marker not in response.text
