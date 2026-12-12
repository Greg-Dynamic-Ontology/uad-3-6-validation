"""IS-5R1S2: reject activation before email verification.

Scenario (features/information-security/IS-5-protect-invitation-activation-
and-introductory-grants.feature, @IS-5R1S2):
  Background:
    Given introductory grants follow the approved onboarding eligibility policy
    And invitation activation requires an authenticated verified email identity
    And invitation codes are protected activation credentials
  Given a recipient knows the activation code
  But the recipient's email identity is not verified
  When activation is requested
  Then activation is denied
  And possession of the code does not replace email verification

Related: IS-5R1S1 (a different verified identity is refused), IT-73R2S5
(the customer-facing form: direct the customer to email verification),
IT-73R3S5 (verification alone does not activate), ADR-0022.

Design assumptions (as agreed for IS-5R1S1):
  * activate_customer_invitation(store, *, activation_code, identity, now)
    in app.services.customer_invitations, with the caller passing the
    signed-in identity as SignedInIdentity(identity_id, email,
    email_verified).
  * A denied activation raises CustomerInvitationActivationDenied.
  * Policy values are explicit TEST configuration, not production values:
    6 introductory credits and a 9-day lifetime.

Expected results (stated here, not taken from the code's output):
  * The identity's email is exactly the invited address and the code is the
    invitation's real code, presented two days after issue (before expiry).
    Only email_verified is False, so the only reason to deny is the missing
    verification. Holding the right code must not make up for it.
  * activate_customer_invitation raises CustomerInvitationActivationDenied.
  * The invitation is still recorded as pending for its recipient.
  * No user, customer account, membership, credit lot or credit history row
    is created.

Deliberately left open: the wording that directs the customer to verify
(IT-73R2S5), and how an identity later becomes verified (hosted sign-in).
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


TEST_GRANT_CREDITS = 6
TEST_LIFETIME = timedelta(days=9)
ISSUED_AT = datetime(2027, 3, 15, 9, 20, tzinfo=timezone.utc)
ATTEMPTED_AT = ISSUED_AT + timedelta(days=2)
RECIPIENT = "unverified.is5r1s2@example.com"
RECIPIENT_IDENTITY_ID = "user_is5r1s2_unverified_recipient"
ADMINISTRATOR = "is5-r1s2-administrator"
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


def test_is_5_r1_s2_reject_activation_before_email_verification(tmp_path, monkeypatch):
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "customer-validation.sqlite3"))
    store = CustomerValidationStore()
    terms = CustomerInvitationTerms(grant_credits=TEST_GRANT_CREDITS, lifetime=TEST_LIFETIME)

    # Given a recipient knows the activation code.
    invitation = issue_customer_invitation(
        store, recipient_email=RECIPIENT, issued_by=ADMINISTRATOR,
        terms=terms, now=ISSUED_AT,
    )
    assert invitation.activation_code, "SETUP: the recipient has the activation code."
    assert ATTEMPTED_AT < invitation.expires_at, "SETUP: the invitation has not expired."
    before = _row_counts(store)

    # But the recipient's email identity is not verified.
    unverified_recipient = SignedInIdentity(
        identity_id=RECIPIENT_IDENTITY_ID, email=RECIPIENT, email_verified=False,
    )

    # When activation is requested, then activation is denied:
    # possession of the code does not replace email verification.
    with pytest.raises(CustomerInvitationActivationDenied):
        activate_customer_invitation(
            store, activation_code=invitation.activation_code,
            identity=unverified_recipient, now=ATTEMPTED_AT,
        )

    recorded = find_customer_invitation(store, invitation.invitation_id)
    assert recorded is not None, "The invitation must still be recorded."
    assert recorded.status == "pending", (
        "IS-5R1S2: a denied attempt must leave the invitation unactivated; "
        f"got status {recorded.status!r}."
    )
    assert _row_counts(store) == before, (
        "IS-5R1S2: a denied activation must not create users, accounts, "
        "memberships, or introductory credits."
    )