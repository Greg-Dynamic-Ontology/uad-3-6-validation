"""IT-97R4S8: Allow an authorized owner to invite after conversion."""

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_invitations import MembershipInvitationStatus
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


def test_allow_an_authorized_owner_to_invite_after_conversion(billing_client, monkeypatch, tmp_path):
    from app.api import customer_validation_entry as entry

    owner = {"id": IDENTITY_ID, "email": "owner@example.test", "email_verified": True,
             "session_token": "private-owner-session"}
    monkeypatch.setattr(entry, "_verified_identity", lambda request: owner)
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, 'solo', '{}', CURRENT_TIMESTAMP)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])
        # Conversion is the precondition. Preserve the original account and owner.
        assert db.execute("""UPDATE customer_signup_accounts SET account_type='company'
                             WHERE customer_account_id=? AND account_type='solo'""", (ACCOUNT_ID,)).rowcount == 1

    def access_state(db):
        return [list(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid")))
                for table in ("entry_users", "entry_memberships", "account_permission_grants")]

    with store.connection() as db:
        before = access_state(db)
    recipient = "new-colleague@example.test"
    response = billing_client.post(
        "/account/invitations",
        headers={"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"},
        json={"customer_account_id": ACCOUNT_ID, "recipient_email": recipient},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["invitation_id"] and body["status"] == MembershipInvitationStatus.PENDING
    assert not response.headers.get("set-cookie")
    with store.connection() as db:
        assert access_state(db) == before
        invitation, = db.execute("SELECT * FROM account_member_invitations")
        assert invitation["invitation_id"] == body["invitation_id"]
        assert invitation["customer_account_id"] == ACCOUNT_ID
        assert invitation["recipient_email"] == recipient
        assert invitation["status"] == MembershipInvitationStatus.PENDING
        for secret in (owner["session_token"], IDENTITY_ID):
            assert secret not in response.text and secret not in str(dict(invitation))
