"""IT-97R15S2: Reject prohibited actions for the auditor."""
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
    "edit_audit_record", "delete_audit_record", "manage_access", "repair_records",
    "replay_transactions", "trigger_synchronization", "approve_refund", "restore_credits",
    "read_report",
])
def test_reject_prohibited_actions_for_the_auditor(action, billing_client, tmp_path, monkeypatch):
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
        db.execute("INSERT INTO persona_assignments VALUES (?, 'auditor', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, 'test:audit:audit-a:read_evidence', 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_users VALUES ('target', 'target-id', 'Private member', '12025550123', 1)")
        db.execute("INSERT INTO entry_memberships VALUES (?, 'target', 'reviewer', 1)", (ACCOUNT_ID,))
        db.execute("INSERT INTO cv_credit_lots VALUES ('private-lot', ?, 'private-payment', 5)", (ACCOUNT_ID,))
        db.execute("INSERT INTO account_validation_cycles VALUES ('unrelated', ?, 'passed-and-closed')",
                   (ACCOUNT_ID,))
        db.execute("INSERT INTO cv_cycles VALUES ('unrelated', ?)", (json.dumps({
            "state": "passed-and-closed", "current_validation_result_id": "private-result",
        }),))
        db.execute("INSERT INTO cv_results VALUES ('private-result', 'unrelated', 'run-a', ?)", (json.dumps({
            "validation_result_id": "private-result", "findings": [{"message": "Private finding"}],
        }),))
        event_id = db.execute("""INSERT INTO entry_audit (event_type, customer_account_id, actor_id)
            VALUES ('access_changed', ?, 'private-actor')""", (ACCOUNT_ID,)).lastrowid
    assert not store.accounts_for_user(USER_ID)

    def evidence():
        # Preserve the original evidence while allowing new denial audit events.
        with store.connection() as db:
            return tuple(db.execute("SELECT * FROM entry_audit WHERE event_id=?", (event_id,)).fetchone())

    account = {"customer_account_id": ACCOUNT_ID}
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}

    def check(permission):
        return billing_client.post("/account/permissions/check", headers=headers,
                                   json={**account, "audit_id": "audit-a", "action": permission})

    assert check("inspect_access_changes").json() == {"allowed": True}
    before, original = business_state(store), evidence()
    responses = [check(action)]
    if action == "manage_access":
        responses.append(billing_client.post("/account/permissions", headers=headers, json={
            **account, "target_user_id": "target", "permission": "manage_roster",
        }))
    elif action == "read_report":
        responses.append(billing_client.get("/validation-cycles/unrelated", params=account))
    elif action == "approve_refund":
        responses.append(billing_client.post("/account/permissions/check", headers=headers, json={
            **account, "case_id": "case-a", "action": "approve_eligible_refund",
        }))
    else:
        # Exercise the real authorization guard without invoking repair, sync or financial services.
        probe = FastAPI()

        @probe.post("/protected")
        def protected(request: Request):
            entry.require_account_permission(request, customer_account_id=ACCOUNT_ID, permission=action)
            pytest.fail("Auditor reached a protected operation")

        with TestClient(probe) as client:
            responses.append(client.post("/protected", headers=headers))

    assert evidence() == original
    assert business_state(store) == before
    for response in responses:
        assert response.status_code == 403, response.text[:200]
        for marker in ("private-actor", "Private member", "private-lot", "private-payment",
                       "private-result", "Private finding"):
            assert marker not in response.text
