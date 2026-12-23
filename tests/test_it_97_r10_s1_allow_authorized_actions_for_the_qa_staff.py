"""IT-97R10S1: Allow authorized QA staff actions on prepared fixtures."""
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("environment", ["test", "staging"])
@pytest.mark.parametrize("action", [
    "run_acceptance_tests", "run_regression_tests", "test_role_boundaries_with_fixtures",
    "test_sponsored_billing_with_fixtures", "record_defect", "verify_fix",
])
def test_allow_authorized_actions_for_the_qa_staff(
    action, environment, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    # Simulate the local test environment and IT-99 QA deployment in isolation.
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", environment)
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    scope = "prepared-qa-fixtures"
    grant = f"{environment}:{action}"
    with store.connection() as db:
        db.execute("DELETE FROM entry_memberships WHERE user_account_id=? AND customer_account_id=?",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_accounts VALUES (?, 'Prepared QA fixtures', 1)", (scope,))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'qa_staff', ?, 1)", (USER_ID, scope))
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

    # The grant cannot cross environments or survive revocation.
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test" if environment == "staging" else "staging")
    assert check().status_code == 403
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", environment)
    with store.connection() as db:
        changed = db.execute("""UPDATE account_permission_grants SET active=0
            WHERE user_account_id=? AND customer_account_id=? AND permission=?""",
            (USER_ID, scope, grant))
        assert changed.rowcount == 1
    assert check().status_code == 403
