"""IT-73R1S1: issue an invitation to a prospective customer.

Scenario (features/IT-73-onboard-a-customer-by-invitation.feature, @IT-73R1S1):
  Background:
    Given the introductory form-credit grant is configured as N credits
    And N is a positive whole number
  Given an authorized administrator has selected a prospective customer's email address
  When the administrator issues a customer invitation
  Then an invitation is recorded for that email address
  And the invitation has an activation code
  And the invitation has an expiration time
  And the invitation offers N introductory form credits
  And the invitation message explains how to sign in and activate the invitation
  And no customer account or form credits are created by issuing the invitation

Related: IS-5 (protects activation; next after IT-73's activation slice),
ADR-0022 (introductory grant), ADR-0025 (one grant per verified license,
not yet in IT-73). Account-membership invitations are a different thing.

Design assumptions (proposed, for Greg's review):
  * An administrator issues invitations through a server-side service,
    app.services.customer_invitations, matching how other operator actions
    run today (for example the development-credit utility). No web page or
    API for issuing is assumed. Who counts as an authorized administrator is
    left open; the issuer is recorded.
  * Invitations are recorded in the customer store (UAD_CUSTOMER_STORE),
    a temporary SQLite file here.
  * Policy values are explicit TEST configuration, not production values:
    N = 7 credits and a lifetime of 14 days. Both are deliberately unusual
    so the test cannot pass on a hard-coded default.

Expected results (stated here, not taken from the code's output):
  * The issued invitation names the selected email address, has a non-empty
    activation code, expires exactly 14 days after issue, offers 7 credits,
    and is pending.
  * Reading it back by id returns the same email, issuer, expiry, offer and
    pending status.
  * The invitation message mentions signing in, the activation code itself,
    the 7 credits, and the expiry date (YYYY-MM-DD).
  * Issuing creates no customer account, membership, user, credit lot or
    credit history row.

Deliberately left open: approved values for N and the lifetime, who may
issue invitations, email delivery (IT-73R2S1), and how the activation code
is protected at rest (IS-5R2).
"""

from datetime import datetime, timedelta, timezone

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_invitations import (
    CustomerInvitationTerms,
    find_customer_invitation,
    issue_customer_invitation,
)


TEST_GRANT_CREDITS = 7
TEST_LIFETIME = timedelta(days=14)
ISSUED_AT = datetime(2027, 1, 4, 15, 30, tzinfo=timezone.utc)
RECIPIENT = "prospect.it73r1s1@example.com"
ADMINISTRATOR = "it73-r1s1-administrator"
ACCOUNT_TABLES = ("entry_accounts", "entry_memberships", "entry_users",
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


def test_it_73_r1_s1_issue_an_invitation_to_a_prospective_customer(tmp_path, monkeypatch):
    # Background: the grant is configured as N credits (explicit test terms).
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "customer-validation.sqlite3"))
    store = CustomerValidationStore()
    terms = CustomerInvitationTerms(grant_credits=TEST_GRANT_CREDITS, lifetime=TEST_LIFETIME)
    assert isinstance(terms.grant_credits, int) and terms.grant_credits > 0
    before = _row_counts(store)

    # Given an authorized administrator has selected an email address,
    # when the administrator issues a customer invitation:
    invitation = issue_customer_invitation(
        store, recipient_email=RECIPIENT, issued_by=ADMINISTRATOR, terms=terms, now=ISSUED_AT,
    )

    # Then an invitation is recorded for that email address,
    assert invitation.recipient_email == RECIPIENT
    assert invitation.status == "pending"
    recorded = find_customer_invitation(store, invitation.invitation_id)
    assert recorded is not None, "IT-73R1S1: the issued invitation must be recorded."
    assert recorded.recipient_email == RECIPIENT
    assert recorded.issued_by == ADMINISTRATOR
    assert recorded.status == "pending"
    # and the invitation has an activation code,
    assert isinstance(invitation.activation_code, str) and invitation.activation_code.strip()
    # and an expiration time,
    expected_expiry = ISSUED_AT + TEST_LIFETIME
    assert invitation.expires_at == expected_expiry
    assert recorded.expires_at == expected_expiry
    # and it offers N introductory form credits.
    assert invitation.offered_credits == TEST_GRANT_CREDITS
    assert recorded.offered_credits == TEST_GRANT_CREDITS
    # And the invitation message explains how to sign in and activate it.
    message = invitation.message.lower()
    assert "sign in" in message, "IT-73R1S1: the message must explain how to sign in."
    assert "activation code" in message
    assert invitation.activation_code.lower() in message
    assert str(TEST_GRANT_CREDITS) in message
    assert expected_expiry.date().isoformat() in message
    # And no customer account or form credits are created by issuing it.
    assert _row_counts(store) == before, (
        "IT-73R1S1: issuing an invitation must not create accounts, users, "
        "memberships, or credits."
    )
