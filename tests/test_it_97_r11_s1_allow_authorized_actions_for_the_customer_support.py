"""IT-97R11S1: Allow support actions only for the assigned customer case."""
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("action", [
    "check_account_status", "read_onboarding_requirements", "check_verification_status",
    "check_transaction_status", "check_validation_status", "refer_billing_discrepancy",
    "refer_interrupted_cycle",
])
def test_allow_authorized_actions_for_the_customer_support(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    # Proposed case-specific extension to the existing environment-scoped grants.
    grant = f"test:case:case-a:{action}"
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'customer_support', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)",
                   (USER_ID, ACCOUNT_ID, grant))
    assert not store.accounts_for_user(USER_ID)

    def check(case_id):
        return billing_client.post(
            "/account/permissions/check",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            json={"customer_account_id": ACCOUNT_ID, "case_id": case_id, "action": action},
        )

    response = check("case-a")
    assert response.status_code == 200, response.text
    assert response.json() == {"allowed": True}
    assert check("case-b").status_code == 403

    with store.connection() as db:
        changed = db.execute("""UPDATE account_permission_grants SET active=0
            WHERE user_account_id=? AND customer_account_id=? AND permission=?""",
            (USER_ID, ACCOUNT_ID, grant))
        assert changed.rowcount == 1
    assert check("case-a").status_code == 403
