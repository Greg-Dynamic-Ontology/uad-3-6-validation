"""IT-97R4S7: A solo owner cannot invite another account member."""

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


def test_enforce_the_individual_account_invitation_restriction_even_for_an_owner(
    billing_client, monkeypatch, tmp_path,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    with store.connection() as db:
        customer_invitations._initialize(db)
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, 'solo', '{}', CURRENT_TIMESTAMP)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])

    account, = store.accounts_for_user(USER_ID)
    assert account["customer_account_id"] == ACCOUNT_ID and "owner" in account["roles"]

    def records():
        with store.connection() as db:
            return {
                table: [tuple(row) for row in db.execute(f'SELECT * FROM "{table}"')]
                for (table,) in db.execute(
                    """SELECT name FROM sqlite_master WHERE type='table'
                       AND (name IN ('entry_users', 'entry_memberships') OR name LIKE '%invitations')"""
                )
                if db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone()
            }

    before = records()
    # Proposed member invitation API, distinct from new customer onboarding.
    response = billing_client.post(
        "/account/invitations",
        headers={"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"},
        json={"customer_account_id": ACCOUNT_ID, "recipient_email": "colleague@example.test"},
    )
    assert records() == before
    assert response.status_code == 403, response.text
