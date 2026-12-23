"""IT-97R9S1: Allow authorized actions for the developer."""
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("action", [
    "run_development_tests", "debug_reproduced_defect", "read_redacted_diagnostics",
    "simulate_payment_failure", "simulate_validation_failure",
])
def test_allow_authorized_actions_for_the_developer(action, billing_client, tmp_path, monkeypatch):
    from app.api import customer_validation_entry as entry

    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "development")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    scope = "approved-development-fixtures"
    grant = f"development:{action}"
    with store.connection() as db:
        # Retain the signed-in identity without any customer role.
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=? AND customer_account_id=?",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_accounts VALUES (?, 'Approved synthetic test data', 1)", (scope,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'developer', ?, 1)", (USER_ID, scope))
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)", (USER_ID, scope, grant))
    assert not store.accounts_for_user(USER_ID)

    def check():
        return billing_client.post(
            "/account/permissions/check",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            json={"customer_account_id": scope, "action": action},
        )

    response = check()
    assert response.status_code == 200, response.text
    assert response.json()["allowed"] is True

    # A development grant must stop working outside development or after revocation.
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")
    assert check().status_code == 403
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "development")
    with store.connection() as db:
        changed = db.execute("""UPDATE account_permission_grants SET active=0
            WHERE user_account_id=? AND customer_account_id=? AND permission=?""",
            (USER_ID, scope, grant))
        assert changed.rowcount == 1
    assert check().status_code == 403
