"""IT-73R1S2: prepare invitations from a membership list.

Scenario (features/IT-73-onboard-a-customer-by-invitation.feature, @IT-73R1S2):
  Given an authorized administrator has a membership list approved for invitation use
  When the administrator selects recipients from that list
  Then the selected recipients can be reviewed before invitations are issued
  And selecting recipients does not send invitations
  And selecting recipients does not create customer accounts or form credits

Design assumptions (proposed, for Greg's review):
  * A "membership list approved for invitation use" is a list of people
    (email and display name) that UAD's operator has permission to invite,
    for example an appraisal association's member list, marked approved by
    the administrator. It is NOT the AMC/lender roster bulk-upload template
    (docs/templates/appraiser-roster-bulk-upload-template.xlsx), which adds
    appraisers to a client's roster under IT-85/IT-87, not prospects to
    invite.
  * Selection is a server-side service in app.services.customer_invitations,
    beside issue_customer_invitation (IT-73R1S1). The selection is recorded
    so it can be reviewed later, before anything is issued.
  * "Does not send invitations" is checked as: no customer invitation is
    recorded (UAD has no mail sender yet, so issuing is the only way an
    invitation could go out).

Expected results (stated here, not taken from the code's output):
  * The selection names the list and the administrator, and is a draft.
  * Reviewing it by id returns exactly the two selected people (email and
    display name) in the order selected, and not the unselected third person.
  * No customer invitation row exists after selecting.
  * No account, membership, user, credit lot or credit history row is created.

Deliberately left open: who approves a list and how, what happens with an
unapproved list or an email that is not on the list, duplicate or
already-invited addresses, and issuing invitations from a reviewed selection.
"""

from datetime import datetime, timezone

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_invitations import (
    InvitationMembershipList,
    MembershipListEntry,
    review_invitation_selection,
    select_invitation_recipients,
)


SELECTED_AT = datetime(2027, 1, 5, 9, 0, tzinfo=timezone.utc)
ADMINISTRATOR = "it73-r1s2-administrator"
ALICE = MembershipListEntry(email="alice.it73r1s2@example.com", display_name="Alice Example")
BOB = MembershipListEntry(email="bob.it73r1s2@example.com", display_name="Bob Example")
CAROL = MembershipListEntry(email="carol.it73r1s2@example.com", display_name="Carol Example")
WATCHED_TABLES = ("customer_invitations", "entry_accounts", "entry_memberships",
                  "entry_users", "cv_credit_lots", "cv_credit_history")


def _row_counts(store):
    with store.connection() as db:
        existing = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        return {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if table in existing else 0
            for table in WATCHED_TABLES
        }


def test_it_73_r1_s2_prepare_invitations_from_a_membership_list(tmp_path, monkeypatch):
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(tmp_path / "customer-validation.sqlite3"))
    store = CustomerValidationStore()
    # Given an authorized administrator has a membership list approved for invitation use.
    membership_list = InvitationMembershipList(
        list_id="it73-r1s2-association-list",
        approved_for_invitation=True,
        entries=(ALICE, BOB, CAROL),
    )
    before = _row_counts(store)

    # When the administrator selects recipients from that list.
    selection = select_invitation_recipients(
        store,
        membership_list=membership_list,
        selected_emails=(BOB.email, ALICE.email),
        selected_by=ADMINISTRATOR,
        now=SELECTED_AT,
    )

    # Then the selected recipients can be reviewed before invitations are issued.
    assert selection.list_id == membership_list.list_id
    assert selection.selected_by == ADMINISTRATOR
    assert selection.status == "draft"
    reviewed = review_invitation_selection(store, selection.selection_id)
    assert reviewed is not None, "IT-73R1S2: the selection must be recorded for review."
    assert reviewed.recipients == (BOB, ALICE), (
        "IT-73R1S2: review must show exactly the selected people, in the order selected."
    )
    assert reviewed.status == "draft"

    # And selecting recipients does not send invitations,
    # and does not create customer accounts or form credits.
    assert _row_counts(store) == before, (
        "IT-73R1S2: selecting recipients must not issue invitations or create "
        "accounts, users, memberships, or credits."
    )
