"""IS-5R2S3: Opening an invitation link does not redeem it.

Exercise the email's actual URL via the ASGI app, without outbound mail or
network access. IT-73R2S2 supplies the successful HTML landing-page contract.
The two clients simulate GET requests only, without executing browser scripts.
"""

from datetime import datetime, timedelta, timezone
import re
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations


def _state(store):
    tables = (
        "customer_invitations", "entry_users", "entry_accounts",
        "entry_memberships", "cv_credit_lots", "cv_credit_history",
        "cv_validation_entitlements",
    )
    with store.connection() as db:
        existing = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        return {
            name: [tuple(row) for row in db.execute(f"SELECT * FROM {name}")]
            if name in existing else [] for name in tables
        }


@pytest.mark.parametrize("agent", [
    pytest.param("Mozilla/5.0", id="browser"),
    pytest.param("EmailLinkScanner/1.0", id="email-link-scanner"),
])
def test_is_5_r2_s3_opening_an_invitation_link_does_not_redeem_it(
    tmp_path, monkeypatch, agent
):
    path = tmp_path / "is5-r2s3.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    # Explicit test policy so missing configuration cannot explain denials.
    monkeypatch.setenv("UAD_ACTIVATION_MAX_FAILURES", "5")
    monkeypatch.setenv("UAD_ACTIVATION_WINDOW_SECONDS", "60")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    now = datetime.now(timezone.utc)
    recipient = "invited.is5r2s3@example.test"
    issued = invitations.issue_customer_invitation(
        store, recipient_email=recipient, issued_by="is5-r2s3-admin",
        terms=invitations.CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)),
        now=now,
    )
    sender = Mock(spec=invitations.OutboundMailSender)
    invitations.send_customer_invitation_email(
        issued, sender=sender, onboarding_base_url="http://testserver"
    )
    sender.send.assert_called_once()
    email = sender.send.call_args.args[0]
    assert email.to == recipient
    code = issued.activation_code
    if not code or code not in email.body:
        pytest.fail("Setup requires a real invitation credential in the private email")
    links = re.findall(r'https?://[^\s<>"]+', email.body)
    assert len(links) == 1
    link = links[0]
    if code.casefold() in link.casefold() or recipient.casefold() in link.casefold():
        pytest.fail("Invitation link discloses private information", pytrace=False)
    url = urlsplit(link)
    assert (url.scheme, url.netloc, url.path) == ("http", "testserver", "/invitations/onboard")
    assert parse_qs(url.query, keep_blank_values=True) == {"invitation": [issued.invitation_id]}
    assert not url.fragment

    pending = invitations.find_customer_invitation(store, issued.invitation_id)
    assert pending and pending.status == "pending" and pending.activated_by is None
    before = _state(store)

    def unchanged():
        assert invitations.find_customer_invitation(store, issued.invitation_id) == pending
        assert _state(store) == before, "Opening the link or a denied attempt changed business state"

    client = TestClient(main.app, follow_redirects=False)
    responses = []
    try:
        for _ in range(2):
            responses.append(client.get(link, headers={"User-Agent": agent, "Accept": "text/html"}))
            unchanged()
    finally:
        client.close()

    # Link access plus the real code cannot replace either identity check.
    for identity in (
        invitations.SignedInIdentity("different", "another@example.test", True),
        invitations.SignedInIdentity("intended", recipient, False),
    ):
        with pytest.raises(invitations.CustomerInvitationActivationDenied):
            invitations.activate_customer_invitation(
                store, activation_code=code, identity=identity, now=now + timedelta(seconds=1)
            )
        unchanged()

    # A missing or broken route must never count as safe onboarding.
    for response in responses:
        assert response.status_code == 200, (
            f"IS-5R2S3: expected a usable onboarding page, got HTTP {response.status_code}"
        )
        assert response.headers.get("content-type", "").startswith("text/html")
        assert "no-store" in response.headers.get("cache-control", "").lower()
        page = response.text.casefold()
        assert "invitation" in page and 'href="/login"' in page
        if code.casefold() in page or recipient.casefold() in page:
            pytest.fail("Public onboarding page disclosed the code or recipient", pytrace=False)
