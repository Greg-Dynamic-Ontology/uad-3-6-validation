"""IT-73R2S1: receive an actionable customer invitation.

Rule IT-73R2: A recipient can begin onboarding from a received invitation.

Scenario (features/IT-73-onboard-a-customer-by-invitation.feature, @IT-73R2S1):
  Given a customer invitation has been issued to a prospective customer's email address
  When the prospective customer receives the invitation email
  Then the email identifies UAD as the service being offered
  And the email includes a link to begin invitation onboarding
  And the email includes the invitation activation code
  And the email states when the invitation expires
  And the email describes the offer of N introductory form credits
  And the email explains that the activation code must be entered on first sign-in

Design assumptions (proposed, for Greg's review):
  * UAD sends email through an outbound-mail port (OutboundMailSender in
    app.services.customer_invitations). The real provider is not chosen yet;
    this test uses an in-memory sender that records what would be delivered,
    so "receives the invitation email" means "the email handed to the port".
  * The onboarding link is <base URL>/invitations/onboard?invitation=<id>.
    The base URL is explicit test configuration (https://uad.test). The link
    carries the invitation id, never the activation code, so a forwarded or
    logged link alone cannot activate anything (groundwork for IS-5).
  * N is explicit test configuration (7), as in IT-73R1S1. The approved
    production value is 10.

Expected results (stated here, not taken from the code's output):
  * Exactly one email is handed to the sender, addressed to the recipient.
  * Its subject names UAD; its body names "UAD 3.6 Validation".
  * The body contains https://uad.test/invitations/onboard?invitation=<id>,
    and that link does not contain the activation code.
  * The body contains the activation code, the expiry date (2027-01-18),
    "7 introductory form credits", and says the code is entered on first
    sign-in.

Deliberately left open: the mail provider and sender address, HTML email,
delivery failures and retries, and the production base URL.
"""

from datetime import datetime, timedelta, timezone
import re

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_invitations import (
    CustomerInvitationTerms,
    issue_customer_invitation,
    send_customer_invitation_email,
)


ISSUED_AT = datetime(2027, 1, 4, 15, 30, tzinfo=timezone.utc)
RECIPIENT = "prospect.it73r2s1@example.com"
BASE_URL = "https://uad.test"


class RecordingMailSender:
    """In-memory outbound-mail sender: records instead of delivering."""

    def __init__(self):
        self.sent = []

    def send(self, email):
        self.sent.append(email)


def test_it_73_r2_s1_receive_an_actionable_customer_invitation(tmp_path, monkeypatch):
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "customer-validation.sqlite3"))
    store = CustomerValidationStore()
    # Given a customer invitation has been issued to a prospective customer's email address.
    invitation = issue_customer_invitation(
        store,
        recipient_email=RECIPIENT,
        issued_by="it73-r2s1-administrator",
        terms=CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)),
        now=ISSUED_AT,
    )
    sender = RecordingMailSender()

    # When the prospective customer receives the invitation email.
    send_customer_invitation_email(invitation, sender=sender, onboarding_base_url=BASE_URL)

    assert len(sender.sent) == 1, "IT-73R2S1: exactly one invitation email is sent."
    email = sender.sent[0]
    assert email.to == RECIPIENT
    body = email.body
    # Then the email identifies UAD as the service being offered.
    assert "UAD" in email.subject
    assert "UAD 3.6 Validation" in body
    # And the email includes a link to begin invitation onboarding,
    link = f"{BASE_URL}/invitations/onboard?invitation={invitation.invitation_id}"
    assert link in body, "IT-73R2S1: the email must link to invitation onboarding."
    links = re.findall(r"https?://\S+", body)
    assert all(invitation.activation_code not in url for url in links), (
        "IT-73R2S1: the activation code must not be carried in a link."
    )
    # and the invitation activation code,
    assert invitation.activation_code in body
    # and when the invitation expires,
    assert "2027-01-18" in body
    # and the offer of N introductory form credits,
    assert "7 introductory form credits" in body
    # and that the activation code must be entered on first sign-in.
    assert re.search(r"first sign-in[^.]*activation code|activation code[^.]*first sign-in",
                     body, re.IGNORECASE), (
        "IT-73R2S1: the email must say the activation code is entered on first sign-in."
    )
