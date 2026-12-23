"""IT-97R13S2: Reject prohibited validation operator actions."""
import json

import pytest

from app.services.account_cycle_validation import CycleStore, ROOT, recover_abandoned_attempt
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "declare_abandonment_on_timeout", "rerun_committed_attempt", "charge_twice",
    "restore_active_worker_credits", "grant_extra_resubmission_credit", "approve_refund",
    "adjust_credit_ledger", "override_findings",
])
def test_reject_prohibited_actions_for_the_validation_operator(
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
        db.execute("INSERT INTO cv_credit_lots VALUES ('private-lot', ?, 'private-payment', 5)", (ACCOUNT_ID,))
        db.execute("INSERT INTO account_validation_cycles VALUES ('cycle-a', ?, 'open')", (ACCOUNT_ID,))
        committed = action in {"rerun_committed_attempt", "charge_twice", "override_findings"}
        cycle = {"state": "open"}
        if committed:
            cycle["current_validation_result_id"] = "private-result"
        db.execute("INSERT INTO cv_cycles VALUES ('cycle-a', ?)", (json.dumps(cycle),))
        db.execute("INSERT INTO cv_attempts VALUES ('attempt-a', 'cycle-a', ?)", (json.dumps({
            "validation_attempt_id": "attempt-a", "validation_cycle_id": "cycle-a",
            "state": "completed" if committed else "running", "started_at": "2025-01-01T00:00:00+00:00",
        }),))
        if committed:
            db.execute("INSERT INTO cv_results VALUES ('private-result', 'cycle-a', 'run-a', ?)", (json.dumps({
                "validation_result_id": "private-result", "validation_attempt_id": "attempt-a",
                "findings": [{"message": "Private finding"}],
            }),))
    assert not store.accounts_for_user(USER_ID)
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    account = {"customer_account_id": ACCOUNT_ID}

    def check(permission):
        return billing_client.post("/account/permissions/check", headers=headers, json={
            **account, "validation_attempt_id": "attempt-a", "action": permission,
        })

    assert check("inspect_overdue_attempt").json() == {"allowed": True}
    before = business_state(store)
    responses = [(check(action), {403})]
    if action in ("declare_abandonment_on_timeout", "restore_active_worker_credits"):
        # Unknown liveness and a known active worker both preclude recovery.
        evidence = None if action == "declare_abandonment_on_timeout" else False
        assert recover_abandoned_attempt(
            store=store, account_id=ACCOUNT_ID, attempt_id="attempt-a",
            confirm_abandoned=lambda attempt_id: evidence,
        ) == "unresolved"
    elif action in ("rerun_committed_attempt", "charge_twice", "grant_extra_resubmission_credit"):
        monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
        report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
        url = "/validation-cycles" if action == "charge_twice" else "/validation-cycles/cycle-a/resubmit"
        responses.append((billing_client.post(url, params=account, headers=headers, json={
            **account, "package_name": report.name, "xml_text": report.read_text(encoding="utf-8-sig"),
        }), {403}))
    elif action == "override_findings":
        responses.append((billing_client.patch("/validation-cycles/cycle-a", params=account,
                                               headers=headers, json={"findings": []}), {403, 405}))
    else:
        # Attempt recovery must not confer financial case privileges.
        permission = "approve_eligible_refund" if action == "approve_refund" else action
        responses.append((billing_client.post("/account/permissions/check", headers=headers, json={
            **account, "case_id": "case-a", "action": permission,
        }), {403}))

    assert business_state(store) == before
    for response, expected in responses:
        assert response.status_code in expected, response.text[:200]
        for marker in ("private-lot", "private-payment", "private-result", "Private finding"):
            assert marker not in response.text
