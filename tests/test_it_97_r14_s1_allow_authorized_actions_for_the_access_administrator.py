"""IT-97R14S1: Check delegated access administration without applying changes."""
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "assign_approved_persona", "revoke_approved_persona",
    "grant_approved_permission", "revoke_approved_permission",
    "inspect_effective_assignments", "investigate_access_discrepancies",
    "record_authorized_access_change",
])
def test_allow_authorized_actions_for_the_access_administrator(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'access_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, 'test:manage_access', 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_accounts VALUES ('B', 'Client B', 1)")
        db.execute("INSERT INTO entry_users VALUES ('target', 'identity-target', 'Other user', '12025550123', 1)")
        # The same target belongs to both accounts. Only A delegates authority to the actor.
        db.executemany("INSERT INTO entry_memberships VALUES (?, 'target', 'reviewer', 1)",
                       [(ACCOUNT_ID,), ("B",)])
    assert not store.accounts_for_user(USER_ID)

    def check(account_id):
        return billing_client.post(
            "/account/permissions/check",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            json={"customer_account_id": account_id, "target_user_id": "target", "action": action},
        )

    before = business_state(store)
    response = check(ACCOUNT_ID)
    assert response.status_code == 200, response.text
    assert response.json() == {"allowed": True}
    assert check("B").status_code == 403
    assert business_state(store) == before

    with store.connection() as db:
        changed = db.execute("""UPDATE account_permission_grants SET active=0
            WHERE user_account_id=? AND customer_account_id=? AND permission='test:manage_access'""",
            (USER_ID, ACCOUNT_ID))
        assert changed.rowcount == 1
    assert check(ACCOUNT_ID).status_code == 403
