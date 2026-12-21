"""IT-73R2S2: open the invitation onboarding link.

Rule IT-73R2: A recipient can begin onboarding from a received invitation.

Scenario (features/IT-73-onboard-a-customer-by-invitation.feature, @IT-73R2S2):
  Given a prospective customer has received an invitation email
  And the prospective customer is not signed in
  When the prospective customer follows the invitation onboarding link
  Then an invitation onboarding page is displayed
  And the page explains how to establish a sign-in identity or use an existing one
  And the page instructs the customer to use the email address that received the invitation
  And opening the link does not activate the invitation
  And no customer account, membership, or introductory credits are created

Design assumptions (proposed, for Greg's review):
  * The link from IT-73R2S1 (/invitations/onboard?invitation=<id>) is served
    by UAD as a public HTML page (no sign-in needed), like /signed-out.
  * The page points to UAD's existing hosted sign-in (/login, WorkOS
    AuthKit), where a person can create a sign-in identity or use an
    existing one.
  * The page tells the visitor to use "the email address that received this
    invitation" but does NOT print the address. Anyone holding the link could
    open the page, so showing the address would disclose it (privacy, IS-5).
    For the same reason the page never shows an activation code.
  * The page is not cached (Cache-Control: no-store), like other UAD pages
    that are specific to one person.
  * Tested in-process with FastAPI's TestClient and no session cookie
    ("not signed in"); no running server, WorkOS call or browser is needed.

Expected results (stated here, not taken from the code's output):
  * GET of the link returns 200 with an HTML page that is not cached.
  * The page names UAD, links to /login, says a sign-in can be created or an
    existing one used, and says to use the email address that received this
    invitation.
  * The page does not contain the recipient's address or the activation code.
  * The invitation is still pending afterwards, and no account, membership,
    user, credit lot or credit history row is created.

Deliberately left open: what an unknown, expired or already-used invitation
shows (IT-73R3, IS-5), and the page's final wording and styling.
"""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_invitations import (
    CustomerInvitationTerms,
    find_customer_invitation,
    issue_customer_invitation,
    send_customer_invitation_email,
)


RECIPIENT = "prospect.it73r2s2@example.com"
WATCHED_TABLES = ("entry_accounts", "entry_memberships", "entry_users",
                  "cv_credit_lots", "cv_credit_history")


class RecordingMailSender:
    def __init__(self):
        self.sent = []

    def send(self, email):
        self.sent.append(email)


def _row_counts(store):
    with store.connection() as db:
        existing = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        return {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if table in existing else 0
            for table in WATCHED_TABLES
        }


def test_it_73_r2_s2_open_the_invitation_onboarding_link(tmp_path, monkeypatch):
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "customer-validation.sqlite3"))
    store = CustomerValidationStore()
    # Given a prospective customer has received an invitation email.
    invitation = issue_customer_invitation(
        store,
        recipient_email=RECIPIENT,
        issued_by="it73-r2s2-administrator",
        terms=CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)),
        now=datetime.now(timezone.utc),
    )
    sender = RecordingMailSender()
    send_customer_invitation_email(invitation, sender=sender, onboarding_base_url="http://testserver")
    path = f"/invitations/onboard?invitation={invitation.invitation_id}"
    assert f"http://testserver{path}" in sender.sent[0].body
    before = _row_counts(store)

    # And the prospective customer is not signed in (no session cookie),
    # when the prospective customer follows the invitation onboarding link:
    with TestClient(main.app, follow_redirects=False) as client:
        response = client.get(path)

    # Then an invitation onboarding page is displayed.
    assert response.status_code == 200, (
        f"IT-73R2S2: the onboarding link must display a page, got {response.status_code}."
    )
    assert response.headers["content-type"].startswith("text/html")
    assert "no-store" in response.headers.get("cache-control", "")
    page = response.text
    lowered = page.lower()
    assert "uad" in lowered
    assert "invitation" in lowered
    # And the page explains how to establish a sign-in identity or use an existing one.
    assert 'href="/login"' in page, "IT-73R2S2: the page must link to UAD sign-in."
    assert "create" in lowered and "existing" in lowered, (
        "IT-73R2S2: the page must explain creating a sign-in or using an existing one."
    )
    # And the page instructs the customer to use the email address that received the invitation.
    assert "email address that received this invitation" in lowered
    assert RECIPIENT.lower() not in lowered, (
        "IT-73R2S2: the public page must not disclose the invited address."
    )
    assert invitation.activation_code.lower() not in lowered

    # And opening the link does not activate the invitation,
    assert find_customer_invitation(store, invitation.invitation_id).status == "pending"
    # and no customer account, membership, or introductory credits are created.
    assert _row_counts(store) == before
