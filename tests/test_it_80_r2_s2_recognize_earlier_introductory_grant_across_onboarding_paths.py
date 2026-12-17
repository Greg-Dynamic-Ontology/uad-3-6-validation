"""IT-80R2S2. Recognize an earlier introductory grant across onboarding paths.

Carry forward the IS-5R3S2 synthetic one-benefit-per-verified-identity policy.
Exercise both the original signup service and current verified-license signup.
The recognition reason is internal and must not be disclosed publicly.
"""
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
import json

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations
from app.services.account_cycle_validation import CycleStore


def _state(store):
    tables = (
        "entry_users", "entry_accounts", "entry_memberships",
        "cv_credit_lots", "cv_credit_history",
    )
    with store.connection() as db:
        return {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in tables
        }


@pytest.mark.parametrize(("first_path", "second_path"), [
    ("invitation", "invitation"),
    ("invitation", "signup"),
    ("signup", "invitation"),
    ("invitation", "verified-signup"),
    ("verified-signup", "invitation"),
], ids=["another-invitation", "signup-after-invitation", "invitation-after-signup",
        "verified-signup-after-invitation", "invitation-after-verified-signup"])
def test_it_80_r2_s2_recognize_earlier_introductory_grant_across_onboarding_paths(
    tmp_path, monkeypatch, first_path, second_path
):
    path = tmp_path / "it80-r2s2.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_ACTIVATION_MAX_FAILURES", "5")
    monkeypatch.setenv("UAD_ACTIVATION_WINDOW_SECONDS", "60")
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    CycleStore(store).initialize()
    identity = invitations.SignedInIdentity(
        identity_id="user_it80r2s2", email="recipient.it80r2s2@example.test", email_verified=True,
    )
    terms = invitations.CustomerInvitationTerms(grant_credits=8, lifetime=timedelta(days=6))
    start = datetime(2027, 5, 3, 10, tzinfo=timezone.utc)
    data = invitations.InvitationOnboardingData(
        display_name="Test Appraiser", phone_number="12025550173", account_type="solo",
        account_information={
            "display_name": "Test Appraisal",
            "primary_contact_name": "Test Appraiser",
            "primary_contact_email": identity.email,
        },
    )

    def issue(when):
        invitation = invitations.issue_customer_invitation(
            CustomerValidationStore(), recipient_email=identity.email,
            issued_by="it80-r2s2-admin", terms=terms, now=when,
        )
        assert invitation.status == "pending" and invitation.activation_code
        assert invitation.expires_at > when + timedelta(minutes=1)
        return invitation

    def lookup(license_number, issuing_state):
        assert (license_number, issuing_state) == ("0008022", "CO")
        return {
            "license_number": license_number, "issuing_state": issuing_state,
            "name": data.display_name, "status": "active",
            "record_reference": "urn:asc:it80-r2-s2",
        }

    def request_grant(pathway, invitation, when):
        reopened = CustomerValidationStore()
        if invitation is not None:
            return invitations.activate_customer_invitation(
                reopened, activation_code=invitation.activation_code,
                identity=identity, now=when, onboarding_data=data,
            )
        if pathway == "verified-signup":
            return invitations.register_customer_without_offer(
                reopened, identity=identity, onboarding_data=data, now=when,
                license_pair=("0008022", "CO"), registry=SimpleNamespace(lookup=lookup),
                offer={"version": "it80-r2-s2-synthetic-v1",
                       "grant_credits": terms.grant_credits,
                       "eligibility": "verified_appraiser", "expiration": "never"},
            )
        signup = getattr(invitations, "complete_customer_signup", None)
        assert callable(signup), (
            "IT-80R2S2: self-service signup is unavailable for the cross-path grant check"
        )
        return signup(
            reopened, identity=identity, onboarding_data=data,
            grant_credits=terms.grant_credits, now=when,
        )

    assert store.user_for_identity(identity.identity_id) is None
    assert not any(_state(store).values())
    first = issue(start) if first_path == "invitation" else None
    original = request_grant(first_path, first, start + timedelta(minutes=1))
    user_id = original.user_account_id
    account_id = original.customer_account_id
    assert user_id and account_id and original.granted_credits == terms.grant_credits

    if first_path == "verified-signup":
        assert original.verification_status == "verified"

    def verify_account():
        reopened = CustomerValidationStore()
        user = reopened.user_for_identity(identity.identity_id)
        assert user and user["user_account_id"] == user_id
        accounts = reopened.accounts_for_user(user_id)
        assert len(accounts) == 1 and accounts[0]["customer_account_id"] == account_id
        assert "owner" in accounts[0]["roles"]
        assert CycleStore(reopened).available_credits(account_id) == terms.grant_credits
        if first is not None:
            saved = invitations.find_customer_invitation(reopened, first.invitation_id)
            assert saved.status == "activated" and saved.activated_by == user_id

    verify_account()
    def grant_records():
        with store.connection() as db:
            return {
                table: [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
                for table in ("customer_signup_grants", "customer_invitation_activations",
                              "appraiser_license_grants")
            }

    records = grant_records()
    assert len(records["customer_signup_grants"]) == int(first_path != "invitation")
    assert len(records["customer_invitation_activations"]) == int(first_path == "invitation")
    assert len(records["appraiser_license_grants"]) == int(first_path == "verified-signup")
    before = _state(store)
    assert len(before["cv_credit_lots"]) == 1
    lot = before["cv_credit_lots"][0]
    assert lot["account_id"] == account_id and lot["remaining"] == terms.grant_credits
    grants = [json.loads(row["document"]) for row in before["cv_credit_history"]]
    grants = [event for event in grants if event["kind"] == "introductory_credits_granted"]
    assert len(grants) == 1
    assert grants[0]["lot_id"] == lot["lot_id"]
    assert grants[0]["customer_account_id"] == account_id
    assert grants[0]["quantity"] == terms.grant_credits

    assert grants[0]["source"] == ("invitation" if first else "signup")
    assert grants[0]["invitation_id"] == (first.invitation_id if first else None)
    if first_path == "verified-signup":
        assert grants[0]["offer_version"] == "it80-r2-s2-synthetic-v1"

    # A new invitation is a separate offer, not a replay of the first request.
    second = issue(start + timedelta(days=1)) if second_path == "invitation" else None
    if first is not None and second is not None:
        assert first.invitation_id != second.invitation_id
    try:
        result = request_grant(second_path, second, start + timedelta(days=1, minutes=1))
    except invitations.CustomerInvitationActivationDenied as denial:
        reason = getattr(denial, "reason_code", None)
    else:
        reason = getattr(result, "reason_code", None)
        assert result.customer_account_id == account_id
        assert result.user_account_id == user_id
        assert result.granted_credits == 0

    verify_account()
    assert _state(CustomerValidationStore()) == before, (
        "IT-80R2S2: a second request changed account, ownership, credit lots or ledger history"
    )
    assert grant_records() == records
    assert reason == "introductory_offer_already_used", (
        "IT-80R2S2: the prior grant must be recognized explicitly. "
        "A generic refusal of existing users does not establish prior-grant eligibility."
    )
