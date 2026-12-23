"""IT-97R9S2: Reject prohibited actions for the developer."""
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "read_report", "retrieve_customer_credentials", "retrieve_session_tokens",
    "issue_refund", "adjust_credit_ledger", "manage_access",
])
def test_reject_prohibited_actions_for_the_developer(action, billing_client, tmp_path, monkeypatch):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "development")
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    scope = "approved-development-fixtures"
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO entry_accounts VALUES (?, 'Synthetic data', 1)", (scope,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'developer', ?, 1)", (USER_ID, scope))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)", [
            (USER_ID, scope, "development:" + permission) for permission in (
                "run_development_tests", "debug_reproduced_defect", "read_redacted_diagnostics",
                "simulate_payment_failure", "simulate_validation_failure",
            )
        ])
        db.execute("INSERT INTO account_validation_cycles VALUES ('customer-report', ?, 'passed-and-closed')",
                   (ACCOUNT_ID,))
        db.execute("INSERT INTO entry_users VALUES ('target', 'target-id', 'Private customer', '12025550123', 1)")
    assert not store.accounts_for_user(USER_ID)
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}

    def check(account_id, permission):
        return billing_client.post("/account/permissions/check", headers=headers,
                                   json={"customer_account_id": account_id, "action": permission})

    assert check(scope, "read_redacted_diagnostics").json()["allowed"] is True
    before = business_state(store)
    responses = [check(scope, action)]
    # Only the authorization environment changes. Storage and identities remain synthetic.
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")
    headers["X-Environment"] = "development"
    responses.append(check(ACCOUNT_ID, action))
    account = {"customer_account_id": ACCOUNT_ID}
    if action == "read_report":
        responses.append(billing_client.get("/validation-cycles/customer-report", params=account, headers=headers))
    elif action == "manage_access":
        responses.append(billing_client.post("/account/permissions", headers=headers, json={
            **account, "target_user_id": "target", "permission": "manage_access",
        }))
    else:
        # Use the real guard with an inert handler, as in R2S3. No secrets or provider calls.
        probe = FastAPI()
        protected = Mock(return_value={"data": "protected-test-marker"})

        @probe.post("/protected")
        def protected_action(request: Request):
            entry.require_account_permission(request, customer_account_id=ACCOUNT_ID, permission=action)
            return protected()

        with TestClient(probe) as client:
            responses.append(client.post("/protected", headers=headers))
        protected.assert_not_called()

    assert business_state(store) == before
    for response in responses:
        assert response.status_code == 403, response.text[:200]
        for marker in ("protected-test-marker", "Private customer", "customer-report", "passed-and-closed"):
            assert marker not in response.text
