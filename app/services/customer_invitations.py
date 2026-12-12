"""Customer-onboarding invitations (IT-73).

These are introductory customer-onboarding invitations. They are not the
account-membership invitations in app/services/account_invitations.py
(IS-5 header: the two are not equivalent).

Implemented: IT-73R1S1 (issue an invitation).
Implemented: IT-73R1S2 (select recipients from an approved membership list
for review; selecting never issues or sends an invitation).
Implemented: IT-73R2S1 (send the invitation email through an outbound-mail
port; the real mail provider is not chosen yet).
Activation (IT-73R3, IS-5R1) is partial: activate_customer_invitation
refuses a code presented by an identity other than the invited recipient
(IS-5R1S1) or by an identity whose email is not verified (IS-5R1S2).
Successful activation (IT-73R3S2) is not implemented yet.

Policy values are not invented here. The number of introductory credits
(N; approved as 10 for the beta) and the invitation lifetime are passed in
as explicit terms by the caller's configuration.

The activation code is returned once, to the issuer, inside the invitation
message. Only a SHA-256 digest of the code is stored, so a recorded
invitation read back later does not expose it (groundwork for IS-5R2).
Issuing an invitation never creates a user, account, membership or credit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
import hashlib
import secrets
from urllib.parse import quote
from uuid import uuid4


@dataclass(frozen=True)
class CustomerInvitationTerms:
    """Approved activation terms supplied by configuration."""

    grant_credits: int
    lifetime: timedelta


@dataclass(frozen=True)
class CustomerInvitation:
    """An issued customer-onboarding invitation.

    activation_code and message are populated only in the result of
    issue_customer_invitation. A recorded invitation read back later has
    activation_code None and an empty message.
    """

    invitation_id: str
    recipient_email: str
    issued_by: str
    issued_at: datetime
    expires_at: datetime
    offered_credits: int
    status: str
    message: str
    activation_code: str | None
    activated_by: str | None = None


_PENDING = "pending"


def _initialize(db) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS customer_invitations (
        invitation_id TEXT PRIMARY KEY,
        recipient_email TEXT NOT NULL,
        issued_by TEXT NOT NULL,
        issued_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        offered_credits INTEGER NOT NULL CHECK (offered_credits > 0),
        status TEXT NOT NULL,
        activation_code_digest TEXT NOT NULL UNIQUE
    )""")


def _new_activation_code() -> str:
    raw = secrets.token_hex(6).upper()
    return "-".join(raw[index:index + 4] for index in range(0, len(raw), 4))


def _digest(activation_code: str) -> str:
    return hashlib.sha256(activation_code.encode("utf-8")).hexdigest()


def _message(recipient_email: str, activation_code: str, offered_credits: int,
             expires_at: datetime) -> str:
    return (
        "You are invited to UAD 3.6 Validation from Dynamic Ontology. "
        f"To accept, sign in to UAD with {recipient_email}, the address that "
        "received this invitation, and verify that email address if asked. "
        f"On your first sign-in, enter your activation code {activation_code}. "
        f"Activating this invitation gives your new customer account "
        f"{offered_credits} introductory form credits. "
        f"This invitation expires on {expires_at.date().isoformat()} "
        f"at {expires_at.strftime('%H:%M %Z').strip()}."
    )


def issue_customer_invitation(
    store,
    *,
    recipient_email: str,
    issued_by: str,
    terms: CustomerInvitationTerms,
    now: datetime,
) -> CustomerInvitation:
    """Record and return a pending invitation for one email address."""
    email = (recipient_email or "").strip()
    if "@" not in email:
        raise ValueError("A customer invitation needs the recipient's email address.")
    if not (issued_by or "").strip():
        raise ValueError("A customer invitation must record who issued it.")
    if type(terms.grant_credits) is not int or terms.grant_credits <= 0:
        raise ValueError("The introductory grant must be a positive whole number of credits.")
    if terms.lifetime <= timedelta(0):
        raise ValueError("The invitation lifetime must be positive.")

    activation_code = _new_activation_code()
    expires_at = now + terms.lifetime
    invitation = CustomerInvitation(
        invitation_id=str(uuid4()),
        recipient_email=email,
        issued_by=issued_by,
        issued_at=now,
        expires_at=expires_at,
        offered_credits=terms.grant_credits,
        status=_PENDING,
        message=_message(email, activation_code, terms.grant_credits, expires_at),
        activation_code=activation_code,
    )
    with store.connection() as db:
        _initialize(db)
        db.execute(
            "INSERT INTO customer_invitations VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (invitation.invitation_id, email, issued_by, now.isoformat(),
             expires_at.isoformat(), terms.grant_credits, _PENDING,
             _digest(activation_code)),
        )
    return invitation


def find_customer_invitation(store, invitation_id: str) -> CustomerInvitation | None:
    """Return the recorded invitation, or None if it does not exist."""
    with store.connection() as db:
        _initialize(db)
        row = db.execute(
            "SELECT * FROM customer_invitations WHERE invitation_id = ?", (invitation_id,),
        ).fetchone()
    if row is None:
        return None
    return CustomerInvitation(
        invitation_id=row["invitation_id"],
        recipient_email=row["recipient_email"],
        issued_by=row["issued_by"],
        issued_at=datetime.fromisoformat(row["issued_at"]),
        expires_at=datetime.fromisoformat(row["expires_at"]),
        offered_credits=row["offered_credits"],
        status=row["status"],
        message="",
        activation_code=None,
    )


# --- IT-73R1S2: prepare invitations from a membership list ---


@dataclass(frozen=True)
class MembershipListEntry:
    """One person on a membership list supplied to UAD."""

    email: str
    display_name: str


@dataclass(frozen=True)
class InvitationMembershipList:
    """A membership list and whether it is approved for invitation use."""

    list_id: str
    approved_for_invitation: bool
    entries: tuple[MembershipListEntry, ...]


@dataclass(frozen=True)
class InvitationRecipientSelection:
    """Recipients chosen from a list, awaiting review before any issue."""

    selection_id: str
    list_id: str
    selected_by: str
    selected_at: datetime
    status: str
    recipients: tuple[MembershipListEntry, ...]


_DRAFT = "draft"


def _initialize_selections(db) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS invitation_recipient_selections (
        selection_id TEXT PRIMARY KEY,
        list_id TEXT NOT NULL,
        selected_by TEXT NOT NULL,
        selected_at TEXT NOT NULL,
        status TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS invitation_selection_recipients (
        selection_id TEXT NOT NULL REFERENCES invitation_recipient_selections,
        position INTEGER NOT NULL,
        email TEXT NOT NULL,
        display_name TEXT NOT NULL,
        PRIMARY KEY (selection_id, position),
        UNIQUE (selection_id, email)
    )""")


def select_invitation_recipients(
    store,
    *,
    membership_list: InvitationMembershipList,
    selected_emails: tuple[str, ...],
    selected_by: str,
    now: datetime,
) -> InvitationRecipientSelection:
    """Record a reviewable selection without issuing or sending invitations.

    Only a list approved for invitation use may be used, and every selected
    address must be on that list, once.
    """
    if not membership_list.approved_for_invitation:
        raise ValueError("This membership list is not approved for invitation use.")
    if not (selected_by or "").strip():
        raise ValueError("A recipient selection must record who made it.")
    by_email = {entry.email: entry for entry in membership_list.entries}
    if len(set(selected_emails)) != len(selected_emails):
        raise ValueError("Each recipient can be selected only once.")
    missing = [email for email in selected_emails if email not in by_email]
    if missing or not selected_emails:
        raise ValueError("Select one or more recipients who are on the approved list.")
    selection = InvitationRecipientSelection(
        selection_id=str(uuid4()),
        list_id=membership_list.list_id,
        selected_by=selected_by,
        selected_at=now,
        status=_DRAFT,
        recipients=tuple(by_email[email] for email in selected_emails),
    )
    with store.connection() as db:
        _initialize_selections(db)
        db.execute(
            "INSERT INTO invitation_recipient_selections VALUES (?, ?, ?, ?, ?)",
            (selection.selection_id, selection.list_id, selected_by,
             now.isoformat(), _DRAFT),
        )
        db.executemany(
            "INSERT INTO invitation_selection_recipients VALUES (?, ?, ?, ?)",
            [(selection.selection_id, position, entry.email, entry.display_name)
             for position, entry in enumerate(selection.recipients)],
        )
    return selection


def review_invitation_selection(store, selection_id: str) -> InvitationRecipientSelection | None:
    """Return a recorded selection for review, or None if it does not exist."""
    with store.connection() as db:
        _initialize_selections(db)
        row = db.execute(
            "SELECT * FROM invitation_recipient_selections WHERE selection_id = ?",
            (selection_id,),
        ).fetchone()
        if row is None:
            return None
        recipients = db.execute(
            "SELECT email, display_name FROM invitation_selection_recipients "
            "WHERE selection_id = ? ORDER BY position",
            (selection_id,),
        ).fetchall()
    return InvitationRecipientSelection(
        selection_id=row["selection_id"],
        list_id=row["list_id"],
        selected_by=row["selected_by"],
        selected_at=datetime.fromisoformat(row["selected_at"]),
        status=row["status"],
        recipients=tuple(
            MembershipListEntry(email=item["email"], display_name=item["display_name"])
            for item in recipients
        ),
    )


# --- IT-73R2S1: receive an actionable invitation email ---


@dataclass(frozen=True)
class OutboundEmail:
    """One plain-text email for UAD's outbound-mail port to deliver."""

    to: str
    subject: str
    body: str


class OutboundMailSender(Protocol):
    """Outbound-mail port. A real provider adapter is not chosen yet;
    tests use an in-memory sender that records what would be delivered."""

    def send(self, email: OutboundEmail) -> None: ...


def send_customer_invitation_email(
    invitation: CustomerInvitation,
    *,
    sender: OutboundMailSender,
    onboarding_base_url: str,
) -> OutboundEmail:
    """Compose the invitation email, hand it to the sender, and return it.

    Only a freshly issued invitation carries its activation code and message,
    so only the result of issue_customer_invitation can be emailed. The
    onboarding link carries the invitation id, never the activation code.
    """
    if not invitation.activation_code or not invitation.message:
        raise ValueError("Only a freshly issued invitation can be emailed.")
    base = (onboarding_base_url or "").strip().rstrip("/")
    if not base.startswith(("https://", "http://")):
        raise ValueError("The onboarding base URL must be an http(s) address.")
    link = f"{base}/invitations/onboard?invitation={quote(invitation.invitation_id)}"
    email = OutboundEmail(
        to=invitation.recipient_email,
        subject="Your invitation to UAD 3.6 Validation",
        body=(
            f"{invitation.message}\n\n"
            f"Begin onboarding here: {link}\n\n"
            "Keep your activation code private. You will be asked for it "
            "on your first sign-in.\n"
        ),
    )
    sender.send(email)
    return email


# --- IS-5R1 / IT-73R3: invitation activation ---


@dataclass(frozen=True)
class SignedInIdentity:
    """The already-authenticated sign-in identity presenting a code.

    Fields mirror what hosted sign-in (WorkOS) reports for a user: id, email
    and email_verified. This service does not authenticate anyone itself.
    """

    identity_id: str
    email: str
    email_verified: bool


class CustomerInvitationActivationDenied(ValueError):
    """Invitation activation was refused; nothing was created."""


@dataclass(frozen=True)
class InvitationOnboardingData:
    """The remaining required data an invited customer enters (IT-73R6).

    account_information holds the customer-account fields required by
    app.services.customer_accounts for the chosen account_type.
    """

    display_name: str
    phone_number: str
    account_type: str
    account_information: dict[str, str]


@dataclass(frozen=True)
class CustomerInvitationActivation:
    """The outcome of a successful invitation activation (IT-73R3S2)."""

    invitation_id: str
    user_account_id: str
    customer_account_id: str
    granted_credits: int


def activate_customer_invitation(
    store,
    *,
    activation_code: str,
    identity: SignedInIdentity,
    now: datetime,
    onboarding_data: InvitationOnboardingData | None = None,
) -> CustomerInvitationActivation:
    """Activate a customer-onboarding invitation for the signed-in identity.

    Implemented: IS-5R1S1 and IS-5R1S2. A code is refused, and nothing is
    created or changed, when the signed-in email is not verified or is not
    the invitation's recipient. Holding the right code never replaces email
    verification. The refusal message names no recipient. An unrecognized
    code is also refused here; its own scenario (IS-5R1S3) is not yet tested.

    Not implemented: successful activation (IT-73R3S2). The onboarding_data
    parameter and the CustomerInvitationActivation result are interface
    stubs for it.
    """
    with store.connection() as db:
        _initialize(db)
        row = db.execute(
            "SELECT recipient_email FROM customer_invitations "
            "WHERE activation_code_digest = ?",
            (_digest(activation_code or ""),),
        ).fetchone()
    if (row is None or not identity.email_verified
            or identity.email != row["recipient_email"]):
        raise CustomerInvitationActivationDenied(
            "This invitation cannot be activated by the signed-in identity."
        )
    raise NotImplementedError("Successful invitation activation is not implemented yet.")


def revoke_customer_invitation(
    store,
    invitation_id: str,
    *,
    revoked_by: str,
    now: datetime,
) -> None:
    """Revoke a pending customer-onboarding invitation so it cannot be activated.

    Stub: the name and signature exist so IS-5R1S3 (revoked example) can
    reach its intended failure. No revocation behavior is implemented yet.
    """
    raise NotImplementedError("Invitation revocation is not implemented yet.")