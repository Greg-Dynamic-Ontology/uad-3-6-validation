"""IT-79R2S2: Issue an actionable personalized invitation.

IT-73R1S1/R2S1 supply issuance and outbound mail. IT-79R2S1 supplies
the reviewed recipient and terms. IS-5R2S1 separately tests secure generation.
Here personalized means addressing the recipient by the reviewed display
name. Approval and authorization are preconditions. The in-memory mailbox
observes the outbound message without contacting a delivery provider.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from inspect import signature
import logging
import re
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations


def test_it_79_r2_s2_issue_an_actionable_personalized_invitation(
    tmp_path, monkeypatch, caplog, capsys,
):
    path = tmp_path / "invitation.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    caplog.set_level(logging.DEBUG, logger=invitations.__name__)

    admin = "authorized-it79-admin"
    recipient = invitations.MembershipListEntry(
        email="member-428@example.test", display_name="Jordan Reyes",
    )
    other = invitations.MembershipListEntry(
        email="member-915@example.test", display_name="Robin Patel",
    )
    selected_at = datetime(2027, 1, 4, 9, 0, tzinfo=timezone.utc)
    issued_at = selected_at + timedelta(days=1, hours=2)
    # Synthetic terms only. The approval precedes issuance by more than a day.
    draft = invitations.select_invitation_recipients(
        store,
        membership_list=invitations.InvitationMembershipList(
            list_id="it79-approved", approved_for_invitation=True, entries=(other, recipient),
        ),
        selected_emails=(recipient.email,), selected_by=admin, now=selected_at,
        terms=invitations.CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)),
    )
    review = invitations.review_invitation_selection(store, draft.selection_id)
    assert review is not None and review.status == "draft"
    assert review.recipients == (recipient,)
    assert review.terms is not None
    approved = review.recipients[0]

    # Exercise the IT-73 baseline even before it accepts the reviewed name.
    # The outgoing name assertion is unconditional on both service versions.
    issue = invitations.issue_customer_invitation
    options = {}
    if "recipient_name" in signature(issue).parameters:
        options["recipient_name"] = approved.display_name
    invitation = issue(
        store, recipient_email=approved.email, issued_by=admin,
        terms=review.terms, now=issued_at, **options,
    )
    mailbox = Mock(spec=invitations.OutboundMailSender)
    invitations.send_customer_invitation_email(
        invitation, sender=mailbox, onboarding_base_url="https://uad.example.test",
    )
    mailbox.send.assert_called_once()
    message = mailbox.send.call_args.args[0]
    assert message.to == recipient.email
    assert message.subject.strip()
    body = message.body
    code = invitation.activation_code
    if not code or not code.strip() or code not in body:
        pytest.fail("IT-79R2S2: missing activation code in the delivered invitation")
    link = "https://uad.example.test/invitations/onboard?invitation=" + invitation.invitation_id
    if re.findall(r"https?://\S+", body) != [link]:
        pytest.fail("IT-79R2S2: expected one onboarding URL containing only the invitation ID")
    assert recipient.email in body
    assert other.email not in body and other.display_name not in body
    assert re.search(r"sign[ -]in", body, re.I)
    assert re.search(r"enter\b[^.]*activation code", body, re.I)
    assert re.search(r"\b7\s+introductory\s+(?:form\s+|validation\s+)?credits\b", body, re.I)
    assert "2027-01-19" in body

    reader = CustomerValidationStore(path=path)
    saved = invitations.find_customer_invitation(reader, invitation.invitation_id)
    assert saved is not None
    assert saved.recipient_email == recipient.email
    assert saved.issued_by == admin
    assert saved.issued_at == issued_at
    assert saved.expires_at == datetime(2027, 1, 19, 11, 0, tzinfo=timezone.utc)
    assert saved.offered_credits == 7
    assert saved.status == "pending" and saved.activated_by is None
    assert saved.activation_code is None and not saved.message
    with reader.connection() as db:
        rows = db.execute(
            "SELECT invitation_id, activation_code_digest FROM customer_invitations"
        ).fetchall()
        assert len(rows) == 1 and rows[0][0] == invitation.invitation_id
        if rows[0][1] != sha256(code.encode()).hexdigest():
            pytest.fail("IT-79R2S2: the recorded verifier does not match the mailed code")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("entry_users", "entry_accounts", "entry_memberships",
                      "customer_invitation_activations", "customer_signup_grants",
                      "cv_credit_lots", "cv_credit_history"):
            if table in tables:
                assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), table
        persisted = "\n".join(db.iterdump())

    console = capsys.readouterr()
    for surface, text in (
        ("persistent data", persisted), ("logs", caplog.text),
        ("console", console.out + console.err), ("subject", message.subject),
        ("ordinary representations", repr(invitation) + repr(message)),
    ):
        if code in text:
            pytest.fail(f"IT-79R2S2: activation code exposed in {surface}")

    if recipient.display_name not in body:
        pytest.fail(
            "IT-79R2S2: invitation email omits the approved recipient's display name",
            pytrace=False,
        )
