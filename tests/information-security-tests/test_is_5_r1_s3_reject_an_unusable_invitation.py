"""IS-5R1S3: reject an unusable invitation.

Scenario Outline (features/information-security/IS-5-protect-invitation-
activation-and-introductory-grants.feature, @IS-5R1S3):
  Background:
    Given introductory grants follow the approved onboarding eligibility policy
    And invitation activation requires an authenticated verified email identity
    And invitation codes are protected activation credentials
  Given an invitation is <condition>
  When its activation is requested
  Then activation is denied
  And no introductory grant is issued
  And the response does not expose another recipient's identity

  Examples covered here: expired, revoked, unrecognized.
  Not covered yet: "already activated by another user" (see below).

Related: IT-73R3S3 (the customer-facing form, with an actionable
explanation), IS-5R1S1, IS-5R1S2, ADR-0022.

Design assumptions (proposed, for Greg's review):
  * Activation is requested through activate_customer_invitation, as for
    IS-5R1S1 and IS-5R1S2. A denial raises
    CustomerInvitationActivationDenied.
  * Revocation is a new service function,
    revoke_customer_invitation(store, invitation_id, *, revoked_by, now).
    Who may revoke is left open; the revoker is recorded by the caller.
  * The person presenting the code is the invited recipient, verified, so
    the condition itself is the only reason to deny. For "unrecognized",
    the code was never issued.
  * "The response" is the denial (the exception and its message). Every
    case also stores an unrelated invitation for another recipient; that
    recipient's address must not appear in the response.
  * Policy values are explicit TEST configuration, not production values:
    4 introductory credits and a 5-day lifetime.

Expected results (stated here, not taken from the code's output):
  * expired: a request one minute after the expiry time is denied.
  * revoked: a request after revocation, before expiry, is denied.
  * unrecognized: a code that was never issued is denied.
  * In every case: no user, customer account, membership, credit lot or
    credit history row is created, and the denial message does not contain
    the other recipient's email address.

Deliberately left open: whether a request at exactly the expiry time is
expired, who may revoke, the explanation wording (IT-73R3S3), and the
"already activated by another user" example, which needs successful
activation (IT-73R3S2) to set up.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_invitations import (
    CustomerInvitationActivationDenied,
    CustomerInvitationTerms,
    SignedInIdentity,
    activate_customer_invitation,
    issue_customer_invitation,
    revoke_customer_invitation,
)


TEST_GRANT_CREDITS = 4
TEST_LIFETIME = timedelta(days=5)
ISSUED_AT = datetime(2027, 4, 5, 13, 10, tzinfo=timezone.utc)
RECIPIENT = "recipient.is5r1s3@example.com"
RECIPIENT_IDENTITY_ID = "user_is5r1s3_recipient"
OTHER_RECIPIENT = "other.recipient.is5r1s3@example.org"
ADMINISTRATOR = "is5-r1s3-administrator"
NEVER_ISSUED_CODE = "0000-0000-0000"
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


@pytest.mark.parametrize("condition", ["expired", "revoked", "unrecognized"])
def test_is_5_r1_s3_reject_an_unusable_invitation(tmp_path, monkeypatch, condition):
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "customer-validation.sqlite3"))
    store = CustomerValidationStore()
    terms = CustomerInvitationTerms(grant_credits=TEST_GRANT_CREDITS, lifetime=TEST_LIFETIME)
    recipient = SignedInIdentity(
        identity_id=RECIPIENT_IDENTITY_ID, email=RECIPIENT, email_verified=True,
    )

    # An unrelated invitation for another recipient, whose address must
    # never appear in the response.
    issue_customer_invitation(
        store, recipient_email=OTHER_RECIPIENT, issued_by=ADMINISTRATOR,
        terms=terms, now=ISSUED_AT,
    )

    # Given an invitation is <condition>.
    if condition == "unrecognized":
        code = NEVER_ISSUED_CODE
        requested_at = ISSUED_AT + timedelta(days=1)
    else:
        invitation = issue_customer_invitation(
            store, recipient_email=RECIPIENT, issued_by=ADMINISTRATOR,
            terms=terms, now=ISSUED_AT,
        )
        code = invitation.activation_code
        assert code != NEVER_ISSUED_CODE, "SETUP: the never-issued code must differ."
        if condition == "expired":
            requested_at = invitation.expires_at + timedelta(minutes=1)
        else:  # revoked
            requested_at = ISSUED_AT + timedelta(days=1)
            assert requested_at < invitation.expires_at, "SETUP: not expired."
            revoke_customer_invitation(
                store, invitation.invitation_id,
                revoked_by=ADMINISTRATOR, now=ISSUED_AT + timedelta(hours=2),
            )
    before = _row_counts(store)

    # When its activation is requested, then activation is denied.
    with pytest.raises(CustomerInvitationActivationDenied) as denial:
        activate_customer_invitation(
            store, activation_code=code, identity=recipient, now=requested_at,
        )

    # And no introductory grant is issued.
    assert _row_counts(store) == before, (
        f"IS-5R1S3 ({condition}): a denied activation must not create users, "
        "accounts, memberships, or introductory credits."
    )
    # And the response does not expose another recipient's identity.
    assert OTHER_RECIPIENT not in str(denial.value), (
        f"IS-5R1S3 ({condition}): the denial must not reveal another "
        "recipient's email address."
    )