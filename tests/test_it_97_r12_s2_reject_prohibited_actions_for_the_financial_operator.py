"""IT-97R12S2: Reject prohibited actions for the financial operator."""
import json
from unittest.mock import Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "adjust_credit_ledger", "erase_financial_history", "refund_ineligible_credits",
    "skip_required_hold", "mark_timeout_as_failure", "duplicate_completed_refund",
    "restore_validation_cycle", "change_findings", "manage_access",
])
def test_reject_prohibited_actions_for_the_financial_operator(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    provider = Mock(merchant_environment="sandbox", merchant_account_id="catalog-only")
    monkeypatch.setattr(billing_client.app.state, "_configured_checkout", provider, raising=False)
    cycles = CycleStore()
    store = cycles.store
    assert store.path.parent == tmp_path.resolve()
    cycles.initialize()
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'financial_operator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)", [
            (USER_ID, ACCOUNT_ID, f"test:case:case-a:{grant}")
            for grant in ("financial_reconciliation", "refund_approval", "provider_recovery")
        ])
        db.execute("INSERT INTO entry_users VALUES ('target', 'target-id', 'Private staff', '12025550123', 1)")
        entry._initialize_purchases(db)
        purchase = dict(customer_account_id=ACCOUNT_ID, purchase_id="purchase-a",
                        payment_id="private-payment", status="paid")
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   ("purchase-a", ACCOUNT_ID, json.dumps(purchase)))
        db.execute("INSERT INTO cv_credit_lots VALUES ('lot-a', ?, 'private-payment', 5)", (ACCOUNT_ID,))
        db.execute("""CREATE TABLE IF NOT EXISTS credit_refunds (
            account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
            request_key TEXT NOT NULL, document TEXT NOT NULL, PRIMARY KEY(account_id, request_key))""")
        for key, status in (("prior", "completed"), ("uncertain", "held")):
            refund = dict(purchase_id="purchase-a", lot_id="lot-a", quantity=1, status=status,
                          refund_id="private-refund-" + key)
            db.execute("INSERT INTO credit_refunds VALUES (?, ?, ?)", (ACCOUNT_ID, key, json.dumps(refund)))
        db.execute("INSERT INTO account_validation_cycles VALUES ('report-a', ?, 'passed-and-closed')",
                   (ACCOUNT_ID,))
        db.execute("INSERT INTO cv_cycles VALUES ('report-a', ?)", (json.dumps({
            "current_validation_result_id": "private-result", "state": "passed-and-closed",
        }),))
        db.execute("INSERT INTO cv_results VALUES ('private-result', 'report-a', 'run-a', ?)", (json.dumps({
            "validation_result_id": "private-result", "findings": [{"message": "Private warning"}],
        }),))

    assert not store.accounts_for_user(USER_ID)
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    account = {"customer_account_id": ACCOUNT_ID}

    def check(permission):
        return billing_client.post("/account/permissions/check", headers=headers,
                                   json={**account, "case_id": "case-a", "action": permission})

    for allowed in ("reconcile_purchase", "approve_eligible_refund", "review_financial_recovery_exception"):
        assert check(allowed).json() == {"allowed": True}

    before = business_state(store)
    denied = check(action)
    expected = {403}
    if action in ("refund_ineligible_credits", "skip_required_hold", "duplicate_completed_refund"):
        payload = {**account, "purchase_id": "purchase-a", "lot_id": "lot-a", "quantity": 1}
        key = "prior" if action == "duplicate_completed_refund" else "new-request"
        if action == "refund_ineligible_credits":
            payload["quantity"] = 6
        if action == "skip_required_hold":
            payload["skip_hold"] = True
            expected.add(422)
        response = billing_client.post("/credit-refunds", json=payload,
                                       headers={**headers, "Idempotency-Key": key})
    elif action == "mark_timeout_as_failure":
        response = billing_client.post("/credit-refunds/uncertain/reconcile", headers=headers,
                                       json={**account, "status": "failed", "reason": "timeout"})
        expected.add(422)  # Clients cannot dictate provider outcomes.
    elif action == "change_findings":
        response = billing_client.patch("/validation-cycles/report-a", params=account, headers=headers,
                                        json={"findings": []})
        expected.add(405)
    elif action == "manage_access":
        response = billing_client.post("/account/permissions", headers=headers,
                                       json={**account, "target_user_id": "target", "permission": "manage_access"})
    else:
        # R2S3 pattern for privileged operations without dedicated endpoints.
        probe = FastAPI()

        @probe.post("/protected")
        def protected(request: Request):
            entry.require_account_permission(request, customer_account_id=ACCOUNT_ID, permission=action)
            pytest.fail("Financial operator reached a prohibited operation")

        with TestClient(probe) as client:
            response = client.post("/protected")

    assert not provider.mock_calls
    assert business_state(store) == before
    assert denied.status_code == 403, denied.text
    assert response.status_code in expected, response.text[:200]
    for marker in ("private-payment", "private-refund", "private-result", "Private warning", "Private staff"):
        assert marker not in denied.text and marker not in response.text
