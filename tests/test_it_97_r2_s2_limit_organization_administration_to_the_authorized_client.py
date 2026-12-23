"""IT-97R2S2: Limit organization administration to the authorized client."""

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("persona", ["amc_administrator", "lender_administrator"])
def test_limit_organization_administration_to_the_authorized_client(
    billing_client, monkeypatch, tmp_path, persona,
):
    from app.api import customer_validation_entry

    monkeypatch.setattr(customer_validation_entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    with store.connection() as db:
        # Seed company records and the proposed explicit permission independently
        # of onboarding and the authorization decision being tested.
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO entry_accounts VALUES ('shared', 'Shared appraiser', 1)")
        for client in ("A", "B"):
            owner = f"owner-{client}"
            db.execute("INSERT INTO entry_users VALUES (?, ?, ?, '12025550123', 1)",
                       (owner, f"identity-{client}", owner))
            db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)", (client, f"Client {client}"))
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'owner', 1)", (client, owner))
            db.execute("""INSERT INTO customer_signup_accounts
                          VALUES (?, ?, 'company', '{}', CURRENT_TIMESTAMP)""", (owner, client))
            db.execute("INSERT INTO persona_assignments VALUES (?, ?, ?, 1)",
                       (USER_ID, persona, client))
            db.execute("""INSERT INTO roster_memberships
                          VALUES (?, ?, 'shared', '0008532', 'CO', 'active', CURRENT_TIMESTAMP, NULL)""",
                       (f"membership-{client}", client))
        db.execute("INSERT INTO account_permission_grants VALUES (?, 'A', 'manage_roster', 1)",
                   (USER_ID,))

    def roster(client):
        return billing_client.get("/account/roster", params={"client_account_id": client})

    allowed, denied = roster("A"), roster("B")
    assert denied.status_code == 403
    assert denied.json() == {"detail": "You cannot view this roster."}
    assert allowed.status_code == 200, allowed.text
    assert set(allowed.json()) == {"memberships"}
    member, = allowed.json()["memberships"]
    assert member["client_account_id"] == "A"
    assert member["appraiser_account_id"] == "shared"
    assert member["roster_membership_id"] == "membership-A"
    assert set(member) <= {
        "roster_membership_id", "client_account_id", "appraiser_account_id",
        "license_number", "issuing_state", "status", "effective_from",
    }

    # The next request must observe revocation even with the same signed-in session.
    with store.connection() as db:
        db.execute("UPDATE account_permission_grants SET active=0 WHERE user_account_id=?",
                   (USER_ID,))
    assert roster("A").status_code == 403
