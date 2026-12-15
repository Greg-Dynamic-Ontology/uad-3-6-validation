"""IT-79R2S1: Review selected invitation recipients before sending.

Extends IT-73R1S2 at the same service boundary. Administrator authorization
is a precondition. Proposed contract: pass server-approved CustomerInvitationTerms
as terms= when selecting recipients and expose review.terms on the saved draft.
The two offers are synthetic examples, not commercial defaults.
"""
from datetime import datetime, timedelta, timezone
from inspect import signature
from unittest.mock import Mock

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations


ADMIN = "it79-authorized-administrator"
NOW = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)
ALICE = invitations.MembershipListEntry(email="alice@example.test", display_name="Alice Gray")
BOB = invitations.MembershipListEntry(email="bob@example.test", display_name="Bob Park")
CAROL = invitations.MembershipListEntry(email="carol@example.test", display_name="Carol Lee")
APPROVED = invitations.InvitationMembershipList(
    list_id="it79-approved", approved_for_invitation=True, entries=(ALICE, BOB, CAROL),
)


def assert_no_side_effects(store, issue, send):
    issue.assert_not_called()
    send.assert_not_called()
    with store.connection() as db:
        existing = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        for table in (
            "customer_invitations", "customer_invitation_activations",
            "entry_users", "entry_accounts", "entry_memberships",
            "customer_signup_accounts", "customer_signup_grants",
            "cv_credit_lots", "cv_credit_history",
        ):
            if table in existing:
                assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, (
                    f"IT-79R2S1: selection or review unexpectedly wrote to {table}"
                )


def test_it_79_r2_s1_review_selected_invitation_recipients_before_sending(
    tmp_path, monkeypatch,
):
    path = tmp_path / "it79-review.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    issue = Mock(side_effect=AssertionError("IT-79R2S1: selection must not issue an invitation"))
    send = Mock(side_effect=AssertionError("IT-79R2S1: selection must not send email"))
    monkeypatch.setattr(invitations, "issue_customer_invitation", issue)
    monkeypatch.setattr(invitations, "send_customer_invitation_email", send)
    assert_no_side_effects(store, issue, send)

    drafts = {}
    select = invitations.select_invitation_recipients
    for recipients, quantity, days in (((BOB, ALICE), 7, 14), ((CAROL,), 3, 5)):
        terms = invitations.CustomerInvitationTerms(
            grant_credits=quantity, lifetime=timedelta(days=days),
        )
        # Exercise the legacy IT-73 path until it accepts terms. The review
        # assertions below are unconditional, including on that baseline.
        options = {"terms": terms} if "terms" in signature(select).parameters else {}
        draft = select(
            store, membership_list=APPROVED,
            selected_emails=tuple(person.email for person in recipients),
            selected_by=ADMIN, now=NOW, **options,
        )
        assert draft.selection_id and draft.selection_id not in drafts
        assert draft.status == "draft"
        drafts[draft.selection_id] = (recipients, quantity, days)
        assert_no_side_effects(store, issue, send)

    # Read through a fresh store after both offers exist. Do not supply
    # terms again at review time or derive expectations from the result.
    reader = CustomerValidationStore(path=path)
    for selection_id, (recipients, quantity, days) in drafts.items():
        reviewed = invitations.review_invitation_selection(reader, selection_id)
        assert reviewed is not None
        assert reviewed.selection_id == selection_id
        assert reviewed.list_id == APPROVED.list_id
        assert reviewed.selected_by == ADMIN
        assert reviewed.selected_at == NOW
        assert reviewed.status == "draft"
        assert reviewed.recipients == recipients
        assert_no_side_effects(reader, issue, send)
        saved = getattr(reviewed, "terms", None)
        assert saved is not None, (
            "IT-79R2S1: draft review returned the selected recipients without "
            "the approved credit quantity and invitation lifetime"
        )
        assert type(saved.grant_credits) is int and saved.grant_credits == quantity
        assert saved.lifetime == timedelta(days=days)
