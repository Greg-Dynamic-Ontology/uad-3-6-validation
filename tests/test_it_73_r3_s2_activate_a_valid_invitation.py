"""IT-73R3S2: activate a valid invitation.

Scenario (features/IT-73-onboard-a-customer-by-invitation.feature, @IT-73R3S2):
  Background:
    Given the introductory form-credit grant is configured as N credits
    And N is a positive whole number
  Given a pending invitation exists for a prospective customer's verified email address
  And the invitation has not expired or been revoked
  And the prospective customer is signed in
  And the prospective customer has not previously received an introductory grant
  And the prospective customer has supplied the remaining required data
  When the prospective customer enters the matching activation code
  Then a durable UAD user is linked to the authenticated identity
  And a customer account is created
  And the UAD user becomes an active owner of that customer account
  And exactly N introductory form credits are granted to that customer account
  And the invitation is recorded as activated by that UAD user
  And the customer can reach the customer-account landing page

Related: IT-73R6 (the remaining required data), IT-73R5S1 (ledger reason
and provenance, not asserted here), IS-5R1S1, IS-5R1S2, IS-5R1S3 (refusals
through the same function), ADR-0022, ADR-0025.

Design assumptions (proposed, for Greg's review):
  * Activation runs through activate_customer_invitation(store, *,
    activation_code, identity, now, onboarding_data) in
    app.services.customer_invitations. It returns a
    CustomerInvitationActivation(invitation_id, user_account_id,
    customer_account_id, granted_credits).
  * The remaining required data (IT-73R6) is passed as
    InvitationOnboardingData(display_name, phone_number, account_type,
    account_information). The account information uses the fields that
    app.services.customer_accounts already requires for a solo account.
  * A recorded invitation exposes activated_by (the UAD user id).
  * "The customer-account landing page" is GET /account/context, the
    signed-in account context. Per IT-73R6S3 it must be reachable before the
    phone number is verified. The signed-in identity is substituted the
    same way as in the IT-67 tests.
  * The credit balance is read with CycleStore.available_credits, the
    same reader customer-account validation uses.
  * Policy values are explicit TEST configuration, not production values:
    N = 8 credits and a 6-day lifetime.

Expected results (stated here, not taken from the code's output):
  * Before activation: no UAD user is linked to the identity and the store
    holds no customer account.
  * Activation returns the invitation id and grants 8 credits.
  * A fresh store object finds a UAD user for the identity, with the
    returned user id.
  * Exactly one active customer account exists, the returned one, and the
    user is an active owner of it.
  * That account has exactly 8 available credits.
  * The invitation is recorded as "activated", activated by that user.
  * GET /account/context returns HTTP 200 and lists that account with the
    owner role.

Deliberately left open: the approved value of N, whether the primary
contact email defaults to the invited address, phone verification
(IT-73R6S3), ledger wording (IT-73R5S1), and the landing page's final
content and route.
"""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from app.services.customer_invitations import (
    CustomerInvitationTerms,
    InvitationOnboardingData,
    SignedInIdentity,
    activate_customer_invitation,
    find_customer_invitation,
    issue_customer_invitation,
)


TEST_GRANT_CREDITS = 8
TEST_LIFETIME = timedelta(days=6)
ISSUED_AT = datetime(2027, 5, 3, 10, 0, tzinfo=timezone.utc)
ACTIVATED_AT = ISSUED_AT + timedelta(days=1)
RECIPIENT = "new.customer.it73r3s2@example.com"
IDENTITY_ID = "user_it73r3s2_invited_customer"
ADMINISTRATOR = "it73-r3s2-administrator"
ONBOARDING_DATA = InvitationOnboardingData(
    display_name="IT-73R3S2 Invited Customer",
    phone_number="12025550173",
    account_type="solo",
    account_information={
        "display_name": "IT-73R3S2 Appraisal",
        "primary_contact_name": "IT-73R3S2 Invited Customer",
        "primary_contact_email": RECIPIENT,
    },
)


def _active_accounts(store):
    with store.connection() as db:
        return [row[0] for row in db.execute(
            "SELECT customer_account_id FROM entry_accounts WHERE active = 1")]


def test_it_73_r3_s2_activate_a_valid_invitation(tmp_path, monkeypatch):
    # Background: the grant is configured as N credits (explicit test terms).
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "customer-validation.sqlite3"))
    # IS-5 requires an explicit activation policy even for the first valid attempt.
    monkeypatch.setenv("UAD_ACTIVATION_MAX_FAILURES", "3")
    monkeypatch.setenv("UAD_ACTIVATION_WINDOW_SECONDS", "60")

    # IS-8 startup settings for the in-process landing-page client only.
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setenv("WORKOS_CLIENT_ID", "client_test_it73")
    monkeypatch.setenv("WORKOS_API_KEY", "sk_test_it73")
    monkeypatch.setenv("WORKOS_COOKIE_PASSWORD", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    monkeypatch.setenv("WORKOS_REDIRECT_URI", "http://testserver/auth/callback")
    store = CustomerValidationStore()
    terms = CustomerInvitationTerms(grant_credits=TEST_GRANT_CREDITS, lifetime=TEST_LIFETIME)

    # Given a pending invitation exists for the customer's verified email,
    # and it has not expired or been revoked.
    invitation = issue_customer_invitation(
        store, recipient_email=RECIPIENT, issued_by=ADMINISTRATOR,
        terms=terms, now=ISSUED_AT,
    )
    assert ACTIVATED_AT < invitation.expires_at, "SETUP: the invitation has not expired."
    # And the customer is signed in, and has never received a grant.
    identity = SignedInIdentity(identity_id=IDENTITY_ID, email=RECIPIENT, email_verified=True)
    assert store.user_for_identity(IDENTITY_ID) is None, "SETUP: no UAD user yet."
    assert _active_accounts(store) == [], "SETUP: no customer account yet."

    # When the customer enters the matching activation code, having
    # supplied the remaining required data.
    activation = activate_customer_invitation(
        store, activation_code=invitation.activation_code, identity=identity,
        now=ACTIVATED_AT, onboarding_data=ONBOARDING_DATA,
    )
    assert activation.invitation_id == invitation.invitation_id
    assert activation.granted_credits == TEST_GRANT_CREDITS

    # Then a durable UAD user is linked to the authenticated identity.
    durable_store = CustomerValidationStore()
    user = durable_store.user_for_identity(IDENTITY_ID)
    assert user is not None, "IT-73R3S2: a UAD user must be linked to the identity."
    assert user["user_account_id"] == activation.user_account_id
    # And a customer account is created.
    assert _active_accounts(durable_store) == [activation.customer_account_id], (
        "IT-73R3S2: exactly one active customer account must be created."
    )
    # And the UAD user becomes an active owner of that customer account.
    accounts = durable_store.accounts_for_user(activation.user_account_id)
    owned = [a for a in accounts if a["customer_account_id"] == activation.customer_account_id]
    assert owned and "owner" in owned[0]["roles"], (
        "IT-73R3S2: the UAD user must be an active owner of the new account."
    )
    # And exactly N introductory form credits are granted to that account.
    assert CycleStore(durable_store).available_credits(
        activation.customer_account_id) == TEST_GRANT_CREDITS, (
        f"IT-73R3S2: the account must hold exactly {TEST_GRANT_CREDITS} credits."
    )
    # And the invitation is recorded as activated by that UAD user.
    recorded = find_customer_invitation(durable_store, invitation.invitation_id)
    assert recorded.status == "activated"
    assert recorded.activated_by == activation.user_account_id

    # And the customer can reach the customer-account landing page.
    from app import main
    from app.api import customer_validation_entry

    monkeypatch.setattr(customer_validation_entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID})
    with TestClient(main.app, follow_redirects=False) as client:
        landing = client.get("/account/context")
    assert landing.status_code == 200, (
        f"IT-73R3S2: the landing page must be reachable; got HTTP {landing.status_code}."
    )
    listed = [a for a in landing.json()["accounts"]
              if a["customer_account_id"] == activation.customer_account_id]
    assert listed and "owner" in listed[0]["roles"], (
        "IT-73R3S2: the landing page must list the new account with the owner role."
    )
