"""IS-5R1S1: reject activation by another verified identity.

Scenario (features/information-security/IS-5-protect-invitation-activation-
and-introductory-grants.feature, @IS-5R1S1):
  Background:
    Given introductory grants follow the approved onboarding eligibility policy
    And invitation activation requires an authenticated verified email identity
    And invitation codes are protected activation credentials
  Given an invitation identifies one recipient email address
  When a different verified email identity presents its activation code
  Then activation is denied
  And no account, membership, or introductory credits are created

Related: IT-73R3S4 (the customer-facing form of this rule, including the
instruction to sign in with the invited address), IT-73R3S2 (successful
activation, not implemented yet), IT-74, ADR-0022. Account-membership
invitations (app/services/account_invitations.py) are a different thing.

Design assumptions (proposed, for Greg's review):
  * Activation runs through the existing customer-onboarding invitation
    service, app.services.customer_invitations, as a new function
    activate_customer_invitation(store, *, activation_code, identity, now).
  * The caller passes the already-authenticated sign-in identity as
    SignedInIdentity(identity_id, email, email_verified). The fields mirror
    what hosted sign-in (WorkOS) reports for a user: id, email and
    email_verified. The service does not authenticate anyone itself.
  * A denied activation raises CustomerInvitationActivationDenied.
  * Invitations and account records live in the customer store
    (UAD_CUSTOMER_STORE), a temporary SQLite file here.
  * Policy values are explicit TEST configuration, not production values:
    9 introductory credits and an 11-day lifetime. ADR-0022 and the IS-5
    header leave the real values open.

Expected results (stated here, not taken from the code's output):
  * The intruder's identity is verified, the code is the invitation's real
    code, and the attempt is made one day after issue (well before expiry),
    so the only reason to deny is the identity mismatch.
  * activate_customer_invitation raises CustomerInvitationActivationDenied.
  * The invitation is still recorded as pending for its original recipient.
  * No user, customer account, membership, credit lot or credit history row
    is created.

Deliberately left open: the wording shown to the person (IT-73R3S4),
whether the response may reveal the invited address (IS-5R1S3), email
address normalization (case, plus-tags), and abuse counting (IS-5R2S2).
A system that denies every activation would also satisfy this scenario;
IT-73R3S2 supplies the matching positive case.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_invitations import (
    CustomerInvitationActivationDenied,
    CustomerInvitationTerms,
    SignedInIdentity,
    activate_customer_invitation,
    find_customer_invitation,
    issue_customer_invitation,
)


TEST_GRANT_CREDITS = 9
TEST_LIFETIME = timedelta(days=11)
ISSUED_AT = datetime(2027, 2, 8, 16, 45, tzinfo=timezone.utc)
ATTEMPTED_AT = ISSUED_AT + timedelta(days=1)
INVITED_RECIPIENT = "invited.is5r1s1@example.com"
OTHER_VERIFIED_EMAIL = "someone.else.is5r1s1@example.net"
OTHER_IDENTITY_ID = "user_is5r1s1_other_identity"
ADMINISTRATOR = "is5-r1s1-administrator"
ACCOUNT_TABLES = ("entry_users", "entry_accounts", "entry_memberships",
                  "cv_credit_lots", "cv_credit_history")


def _row_counts(store):
    with store.connection() as db:
        existing = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        return {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if table in existing else 0
            for table in ACCOUNT_TABLES
        }


def test_is_5_r1_s1_reject_activation_by_another_verified_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "customer-validation.sqlite3"))
    store = CustomerValidationStore()
    terms = CustomerInvitationTerms(grant_credits=TEST_GRANT_CREDITS, lifetime=TEST_LIFETIME)

    # Given an invitation identifies one recipient email address.
    invitation = issue_customer_invitation(
        store, recipient_email=INVITED_RECIPIENT, issued_by=ADMINISTRATOR,
        terms=terms, now=ISSUED_AT,
    )
    assert invitation.recipient_email == INVITED_RECIPIENT, "SETUP: one named recipient."
    assert invitation.activation_code, "SETUP: the invitation has an activation code."
    assert ATTEMPTED_AT < invitation.expires_at, "SETUP: the invitation has not expired."
    before = _row_counts(store)

    other_identity = SignedInIdentity(
        identity_id=OTHER_IDENTITY_ID, email=OTHER_VERIFIED_EMAIL, email_verified=True,
    )

    # When a different verified email identity presents its activation code,
    # then activation is denied.
    with pytest.raises(CustomerInvitationActivationDenied):
        activate_customer_invitation(
            store, activation_code=invitation.activation_code,
            identity=other_identity, now=ATTEMPTED_AT,
        )

    recorded = find_customer_invitation(store, invitation.invitation_id)
    assert recorded is not None, "The invitation must still be recorded."
    assert recorded.status == "pending", (
        "IS-5R1S1: a denied attempt must leave the invitation unactivated; "
        f"got status {recorded.status!r}."
    )
    assert recorded.recipient_email == INVITED_RECIPIENT, (
        "IS-5R1S1: the invitation must still name its original recipient."
    )
    # And no account, membership, or introductory credits are created.
    assert _row_counts(store) == before, (
        "IS-5R1S1: a denied activation must not create users, accounts, "
        "memberships, or introductory credits."
    )