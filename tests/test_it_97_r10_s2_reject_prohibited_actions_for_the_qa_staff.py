"""IT-97R10S2: Reject prohibited QA actions using simulated production data."""
import json

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.services.account_cycle_validation import CycleStore, ROOT
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("environment", ["test", "staging"])
@pytest.mark.parametrize("action", [
    "reuse_qa_grant", "read_appraisal", "spend_credits", "change_findings",
    "approve_refund", "grant_staff_access",
])
def test_reject_prohibited_actions_for_the_qa_staff(
    environment, action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", environment)
    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    cycles = CycleStore()
    store = cycles.store
    assert store.path.parent == tmp_path.resolve()
    cycles.initialize()
    scope = "prepared-qa-fixtures"
    grants = ("run_acceptance_tests", "run_regression_tests", "test_role_boundaries_with_fixtures",
              "test_sponsored_billing_with_fixtures", "record_defect", "verify_fix")
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO entry_accounts VALUES (?, 'QA fixtures', 1)", (scope,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'qa_staff', ?, 1)", (USER_ID, scope))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)", [
            (USER_ID, scope, f"{environment}:{permission}") for permission in grants
        ])
        db.execute("INSERT INTO entry_users VALUES ('target', 'target-id', 'Private staff', '12025550123', 1)")
        db.execute("INSERT INTO cv_credit_lots VALUES ('private-lot', ?, 'private-payment', 5)", (ACCOUNT_ID,))
        state = "passed-and-closed"
        db.execute("INSERT INTO account_validation_cycles VALUES ('report', ?, ?)", (ACCOUNT_ID, state))
        db.execute("INSERT INTO cv_cycles VALUES ('report', ?)", (json.dumps({
            "state": state, "current_validation_result_id": "private-result",
        }),))
        db.execute("INSERT INTO cv_results VALUES ('private-result', 'report', 'run', ?)", (json.dumps({
            "validation_result_id": "private-result", "validation_run_id": "run",
            "findings": [{"message": "Private finding"}], "passed": True,
        }),))
    assert not store.accounts_for_user(USER_ID)
    assert cycles.available_credits(ACCOUNT_ID) == 5
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    account = {"customer_account_id": ACCOUNT_ID}

    def check(permission):
        return billing_client.post("/account/permissions/check", headers=headers,
                                   json={"customer_account_id": scope, "action": permission})

    # Prove each grant works before replaying it under the production policy.
    for grant in grants if action == "reuse_qa_grant" else grants[:1]:
        assert check(grant).json()["allowed"] is True

    before = business_state(store)
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")
    headers["X-Environment"] = environment
    expected = {403}
    if action == "reuse_qa_grant":
        responses = [check(grant) for grant in grants]
    elif action == "read_appraisal":
        responses = [billing_client.get("/validation-cycles/report", params=account, headers=headers)]
    elif action == "spend_credits":
        report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
        responses = [billing_client.post("/validation-cycles", params=account, headers=headers, json={
            **account, "package_name": report.name, "xml_text": report.read_text(encoding="utf-8-sig"),
        })]
    elif action == "change_findings":
        expected.add(405)  # The report resource may be read-only.
        responses = [billing_client.patch("/validation-cycles/report", headers=headers,
                                          params=account, json={"findings": []})]
    elif action == "grant_staff_access":
        responses = [billing_client.post("/account/permissions", headers=headers, json={
            **account, "target_user_id": "target", "permission": "manage_access",
        })]
    else:
        # Exercise the application guard without calling a payment provider.
        probe = FastAPI()

        @probe.post("/approve")
        def approve(request: Request):
            entry.require_account_permission(request, customer_account_id=ACCOUNT_ID, permission="approve_refund")
            pytest.fail("QA staff reached refund approval")

        with TestClient(probe) as client:
            responses = [client.post("/approve", headers=headers)]

    assert business_state(store) == before
    for response in responses:
        assert response.status_code in expected, response.text[:200]
        for marker in ("private-result", "Private finding", "private-payment", "private-lot", "Private staff"):
            assert marker not in response.text
