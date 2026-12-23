"""IT-97R15S1: Authorize read-only evidence access within an approved audit."""
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "inspect_access_changes", "inspect_transaction_history", "inspect_recovery_evidence",
    "compare_sqlite_with_derived_rdf", "document_audit_exception", "refer_audit_exception",
])
def test_allow_authorized_actions_for_the_auditor(action, billing_client, tmp_path, monkeypatch):
    from app.api import customer_validation_entry as entry

    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    grant = "test:audit:audit-a:read_evidence"
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'auditor', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)", (USER_ID, ACCOUNT_ID, grant))
        db.execute("""INSERT INTO entry_audit (event_type, customer_account_id, actor_id)
                      VALUES ('access_changed', ?, 'private-actor')""", (ACCOUNT_ID,))
    assert not store.accounts_for_user(USER_ID)

    def check(audit_id):
        return billing_client.post(
            "/account/permissions/check",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            json={"customer_account_id": ACCOUNT_ID, "audit_id": audit_id, "action": action},
        )

    before = business_state(store)
    response = check("audit-a")
    assert response.status_code == 200, response.text
    assert response.json() == {"allowed": True}
    assert check("audit-b").status_code == 403
    assert business_state(store) == before

    # The shared snapshot excludes entry_audit. Check the original evidence separately.
    with store.connection() as db:
        assert db.execute("""SELECT count(*) FROM entry_audit WHERE customer_account_id=?
            AND event_type='access_changed' AND actor_id='private-actor'""", (ACCOUNT_ID,)).fetchone()[0] == 1
        changed = db.execute("""UPDATE account_permission_grants SET active=0
            WHERE user_account_id=? AND customer_account_id=? AND permission=?""",
            (USER_ID, ACCOUNT_ID, grant))
        assert changed.rowcount == 1
    assert check("audit-a").status_code == 403
