"""IT-97R8S1: Allow authorized actions for the billing administrator."""
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("action", [
    "purchase_credits", "read_credit_balance", "inspect_credit_ledger", "inspect_purchases",
    "read_invoice", "check_payments", "check_refund_status", "trace_charge",
])
def test_allow_authorized_actions_for_the_billing_administrator(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    role = CustomerAccountRole.BILLING_ADMINISTRATOR.value
    account, = store.accounts_for_user(USER_ID)
    assert account["customer_account_id"] == ACCOUNT_ID
    assert set(account["roles"]) == {role}
    with store.connection() as db:
        db.execute("INSERT INTO persona_assignments VALUES (?, 'billing_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))

    def check():
        return billing_client.post(
            "/account/permissions/check",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            json={"customer_account_id": ACCOUNT_ID, "action": action},
        )

    response = check()
    assert response.status_code == 200, response.text
    assert response.json()["allowed"] is True

    # The persona alone must never retain access after the account role is revoked.
    with store.connection() as db:
        changed = db.execute("""UPDATE entry_memberships SET active=0
            WHERE user_account_id=? AND customer_account_id=? AND role=?""",
            (USER_ID, ACCOUNT_ID, role))
        assert changed.rowcount == 1
    assert check().status_code == 403
