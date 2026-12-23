"""IT-97R4S1: Establish an individual account without an employer or sponsor."""

from datetime import datetime, timezone
from unittest.mock import Mock

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_invitations import (
    InvitationOnboardingData, SignedInIdentity, register_customer_without_offer,
)


def test_establish_an_individual_account_without_an_employer_or_sponsor(tmp_path):
    store = CustomerValidationStore(tmp_path / "solo.sqlite3")
    identity = SignedInIdentity("solo-97", "solo@example.test", True)
    data = InvitationOnboardingData(
        display_name="Casey Morgan", phone_number="12025550197", account_type="solo",
        account_information={
            "display_name": "Morgan Appraisal", "primary_contact_name": "Casey Morgan",
            "primary_contact_email": identity.email,
        },
    )
    registry = Mock()
    registry.lookup.return_value = {
        "license_number": "000971", "issuing_state": "CO", "status": "active",
        "name": data.display_name, "record_reference": "urn:example:asc:CO:000971",
    }
    signup = register_customer_without_offer(
        store, identity=identity, onboarding_data=data, now=datetime.now(timezone.utc),
        license_pair=("000971", "CO"), registry=registry,
    )
    assert signup.verification_status == "verified"
    user = signup.user_account_id
    account = signup.customer_account_id
    with store.connection() as db:
        assert db.execute("SELECT 1 FROM roster_memberships").fetchone() is None
        # An explicit persona in another scope must not create any role there.
        db.execute("INSERT INTO entry_accounts VALUES ('other', 'Other account', 1)")
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', 'other', 1)", (user,))

    visible, = store.accounts_for_user(user)
    assert visible["customer_account_id"] == account
    expected = {"owner", "billing administrator", "validator", "reviewer"}
    with store.connection() as db:
        rows = db.execute("""SELECT customer_account_id, role FROM entry_memberships
                             WHERE user_account_id=? AND active=1""", (user,))
        assert {tuple(row) for row in rows} == {(account, role) for role in expected}
    assert set(visible["roles"]) == expected
