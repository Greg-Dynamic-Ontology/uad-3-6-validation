"""IT-97R12S1: Check financial case permissions without executing transactions."""
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("action,required_grant", [
    ("reconcile_purchase", "financial_reconciliation"),
    ("reconcile_credit_entry", "financial_reconciliation"),
    ("inspect_provider_transaction", "financial_reconciliation"),
    ("approve_eligible_refund", "refund_approval"),
    ("initiate_eligible_refund_with_hold", "refund_approval"),
    ("investigate_uncertain_provider_response", "provider_recovery"),
    ("apply_verified_refund_result_once", "provider_recovery"),
    ("review_financial_recovery_exception", "provider_recovery"),
])
def test_allow_authorized_actions_for_the_financial_operator(
    action, required_grant, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=?", (USER_ID,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'financial_operator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)", [
            (USER_ID, ACCOUNT_ID, f"test:case:case-a:{grant}")
            for grant in ("financial_reconciliation", "refund_approval", "provider_recovery")
        ])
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

    # The two remaining grants must not substitute for the revoked permission.
    with store.connection() as db:
        changed = db.execute("""UPDATE account_permission_grants SET active=0
            WHERE user_account_id=? AND customer_account_id=? AND permission=?""",
            (USER_ID, ACCOUNT_ID, f"test:case:case-a:{required_grant}"))
        assert changed.rowcount == 1
    assert check("case-a").status_code == 403
