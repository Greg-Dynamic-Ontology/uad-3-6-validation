"""IT-97R6S1: Allow authorized actions for the lender administrator.

Account-level permission API. Resource checks still apply at execution.
"""
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_accounts import CustomerAccountRole as Role
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("action,grant", [
    ("add_verified_appraiser", "manage_roster"),
    ("end_membership_preserving_history", "manage_roster"),
    ("sponsor_order", "manage_sponsorship"),
    ("inspect_assigned_validation_history", Role.REVIEWER.value),
    ("purchase_credits", Role.BILLING_ADMINISTRATOR.value),
    ("view_transactions", Role.BILLING_ADMINISTRATOR.value),
], ids=lambda value: str(value))
def test_allow_authorized_actions_for_the_lender_administrator(
    action, grant, billing_client, monkeypatch, tmp_path,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    # The fixture already grants billing for this one account (lender A).
    permissions = ("manage_roster", "manage_sponsorship")
    with store.connection() as db:
        db.execute("INSERT INTO persona_assignments VALUES (?, 'lender_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, Role.REVIEWER.value))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)",
                       [(USER_ID, ACCOUNT_ID, permission) for permission in permissions])

    def check():
        return billing_client.post(
            "/account/permissions/check",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            json={"customer_account_id": ACCOUNT_ID, "action": action},
        )

    response = check()
    assert response.status_code == 200, response.text
    assert response.json()["allowed"] is True

    with store.connection() as db:
        if grant in permissions:
            changed = db.execute("""UPDATE account_permission_grants SET active=0
                WHERE user_account_id=? AND customer_account_id=? AND permission=?""",
                (USER_ID, ACCOUNT_ID, grant))
        else:
            changed = db.execute("""UPDATE entry_memberships SET active=0
                WHERE user_account_id=? AND customer_account_id=? AND role=?""",
                (USER_ID, ACCOUNT_ID, grant))
        assert changed.rowcount == 1
    assert check().status_code == 403
