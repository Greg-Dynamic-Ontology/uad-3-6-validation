"""IT-97R14S2: Reject prohibited actions for the access administrator."""
import json

import pytest
from rdflib import Graph

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state
from tests.test_it_97_r3_s4_rebuild_the_derived_representation_safely import active_assignment


@pytest.mark.parametrize("action", [
    "self_escalation", "exceed_delegation", "read_appraisal", "issue_refund",
    "skip_audit", "erase_prior_changes", "rdf_only",
])
def test_reject_prohibited_actions_for_the_access_administrator(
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
        db.execute("INSERT INTO entry_users VALUES ('target', 'target-id', 'Private member', '12025550123', 1)")
        db.execute("INSERT INTO entry_memberships VALUES (?, 'target', 'reviewer', 1)", (ACCOUNT_ID,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'access_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, 'test:manage_access', 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO account_validation_cycles VALUES ('report-a', ?, 'passed-and-closed')",
                   (ACCOUNT_ID,))
        db.execute("INSERT INTO cv_cycles VALUES ('report-a', ?)", (json.dumps({
            "state": "passed-and-closed", "current_validation_result_id": "private-result",
        }),))
        db.execute("INSERT INTO cv_results VALUES ('private-result', 'report-a', 'run-a', ?)", (json.dumps({
            "validation_result_id": "private-result", "findings": [{"message": "Private finding"}],
        }),))
    store.assign_persona(actor_id=USER_ID, user_account_id="target",
                         persona_code="appraisal_reviewer", scope=ACCOUNT_ID)
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    account = {"customer_account_id": ACCOUNT_ID}

    def check(operation, target="target"):
        return billing_client.post("/account/permissions/check", headers=headers,
                                   json={**account, "target_user_id": target, "action": operation})

    def grant(target, permission, **extra):
        return billing_client.post("/account/permissions", headers=headers, json={
            **account, "target_user_id": target, "permission": permission, **extra,
        })

    assert check("grant_approved_permission").json() == {"allowed": True}
    if action == "rdf_only":
        # Keep the previous derived graph and grant, but revoke the authoritative assignment.
        graph = Graph()
        store.sync_persona_assignments(graph)
        with store.connection() as db:
            assert db.execute("""UPDATE persona_assignments SET active=0
                WHERE user_account_id=? AND persona_code='access_administrator' AND scope=?""",
                (USER_ID, ACCOUNT_ID)).rowcount == 1
        assert active_assignment(ACCOUNT_ID) <= set(graph)

    before = business_state(store)
    assert before["persona_assignment_audit"]
    if action == "self_escalation":
        responses = [(check("grant_approved_permission", USER_ID), 403), (grant(USER_ID, "issue_refund"), 403)]
    elif action == "exceed_delegation":
        responses = [(grant("target", "issue_refund"), 403)]
    elif action == "read_appraisal":
        responses = [(billing_client.get("/validation-cycles/report-a", params=account), 403)]
    elif action == "issue_refund":
        responses = [(billing_client.post("/credit-refunds", headers={**headers, "Idempotency-Key": "it97-r14"},
                      json={**account, "purchase_id": "purchase-a", "lot_id": "lot-a", "quantity": 1}), 403)]
    elif action == "skip_audit":
        responses = [(check("skip_audit"), 403), (grant("target", "manage_roster", skip_audit=True), 422)]
    elif action == "erase_prior_changes":
        responses = [(check("erase_prior_changes"), 403)]
    else:
        responses = [(check("grant_approved_permission"), 403), (grant("target", "manage_roster"), 403)]

    assert business_state(store) == before
    for response, status in responses:
        assert response.status_code == status, response.text[:200]
        for marker in ("private-result", "Private finding", "Private member", "target-id"):
            assert marker not in response.text
