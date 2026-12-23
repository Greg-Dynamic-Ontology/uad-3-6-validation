"""IT-97R11S2: Reject prohibited customer support actions."""
import json

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "verify_license", "bypass_authentication", "read_report", "read_unrelated_records",
    "issue_refund", "restore_credits", "impersonate_customer", "manage_access",
])
def test_reject_prohibited_actions_for_the_customer_support(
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
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'customer_support', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)", [
            (USER_ID, ACCOUNT_ID, f"test:case:case-a:{permission}") for permission in (
                "check_account_status", "read_onboarding_requirements", "check_verification_status",
                "check_transaction_status", "check_validation_status", "refer_billing_discrepancy",
                "refer_interrupted_cycle",
            )
        ])
        db.execute("INSERT INTO entry_accounts VALUES ('other', 'Private customer', 1)")
        db.execute("INSERT INTO cv_credit_lots VALUES ('private-lot', ?, 'private-payment', 5)", (ACCOUNT_ID,))
        db.execute("INSERT INTO account_validation_cycles VALUES ('report-a', ?, 'passed-and-closed')",
                   (ACCOUNT_ID,))
        db.execute("INSERT INTO cv_cycles VALUES ('report-a', ?)", (json.dumps({
            "state": "passed-and-closed", "current_validation_result_id": "private-result",
        }),))
        db.execute("INSERT INTO cv_results VALUES ('private-result', 'report-a', 'run-a', ?)", (json.dumps({
            "validation_result_id": "private-result", "findings": [{"message": "Private finding"}],
        }),))

    assert not store.accounts_for_user(USER_ID)
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    account = {"customer_account_id": ACCOUNT_ID}

    def check(permission, account_id=ACCOUNT_ID, case_id="case-a"):
        return billing_client.post("/account/permissions/check", headers=headers, json={
            "customer_account_id": account_id, "case_id": case_id, "action": permission,
        })

    assert check("check_account_status").json() == {"allowed": True}
    before = business_state(store)
    responses = [(check(action), {403})]
    if action == "bypass_authentication":
        monkeypatch.setattr(entry, "_verified_identity", lambda request: None)
        responses.append((check("check_account_status"), {401}))
    elif action == "read_report":
        responses.append((billing_client.get("/validation-cycles/report-a", params=account), {403}))
    elif action == "read_unrelated_records":
        responses.extend([
            (check("check_account_status", account_id="other"), {403}),
            (check("check_account_status", case_id="case-b"), {403}),
            (billing_client.get("/credit-packages", params={"customer_account_id": "other"}), {403}),
        ])
    elif action == "manage_access":
        responses.append((billing_client.post("/account/permissions", headers=headers, json={
            **account, "target_user_id": USER_ID, "permission": "manage_access",
        }), {403}))
    else:
        # Exercise the real server guard without executing privileged operations.
        probe = FastAPI()

        @probe.post("/protected")
        def protected(request: Request):
            entry.require_account_permission(request, customer_account_id=ACCOUNT_ID, permission=action)
            pytest.fail("Support reached a privileged operation")

        with TestClient(probe) as client:
            responses.append((client.post("/protected", headers=headers), {403}))

    assert business_state(store) == before
    for response, expected in responses:
        assert response.status_code in expected, response.text[:200]
        for marker in ("Private customer", "private-result", "Private finding", "private-lot", "private-payment"):
            assert marker not in response.text
