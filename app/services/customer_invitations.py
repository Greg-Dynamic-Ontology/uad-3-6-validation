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
IS-5R1S3 records revocation and prevents redemption of revoked invitations.
IS-5R2S2 limits failed attempts per verified identity using a fixed window.
IS-5R3S1 commits onboarding and the introductory grant once per invitation.
IS-5R3S2 shares grant eligibility across invitations and self-service signup.

Policy values are not invented here. The number of introductory credits
(N; approved as 10 for the beta) and the invitation lifetime are passed in
as explicit terms by the caller's configuration.

The activation code is returned once, to the issuer, inside the invitation
message. Only a SHA-256 digest of the code is stored, so a recorded
invitation read back later does not expose it (groundwork for IS-5R2).
Issuing an invitation never creates a user, account, membership or credit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
import hashlib
import json
from math import ceil
import os
import secrets
from urllib.parse import quote
from uuid import uuid4

from app.services.customer_accounts import _validated_account_information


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
    message: str = field(repr=False)
    activation_code: str | None = field(repr=False)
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
    db.execute("""CREATE TABLE IF NOT EXISTS customer_invitation_activations (
        invitation_id TEXT PRIMARY KEY REFERENCES customer_invitations(invitation_id),
        user_account_id TEXT NOT NULL UNIQUE REFERENCES entry_users(user_account_id),
        customer_account_id TEXT NOT NULL UNIQUE REFERENCES entry_accounts(customer_account_id),
        account_type TEXT NOT NULL,
        account_information TEXT NOT NULL,
        lot_id TEXT NOT NULL UNIQUE,
        granted_credits INTEGER NOT NULL CHECK(granted_credits > 0),
        activated_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_grants (
        user_account_id TEXT PRIMARY KEY REFERENCES entry_users(user_account_id),
        customer_account_id TEXT NOT NULL UNIQUE REFERENCES entry_accounts(customer_account_id),
        account_type TEXT NOT NULL,
        account_information TEXT NOT NULL,
        lot_id TEXT NOT NULL UNIQUE,
        granted_credits INTEGER NOT NULL CHECK(granted_credits > 0),
        granted_at TEXT NOT NULL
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
            """SELECT i.*, a.user_account_id AS activated_by
               FROM customer_invitations i LEFT JOIN customer_invitation_activations a
               USING(invitation_id) WHERE i.invitation_id=?""", (invitation_id,),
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
        activated_by=row["activated_by"],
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
    body: str = field(repr=False)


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
    """Generic public denial with optional internal restriction metadata."""

    def __init__(self, *, retry_after_seconds: int | None = None,
                 reason_code: str | None = None):
        super().__init__("This invitation cannot be activated by the signed-in identity.")
        self.retry_after_seconds = retry_after_seconds
        self.reason_code = reason_code


def _activation_policy() -> tuple[int, int]:
    """Require an explicit positive failure limit and window. No policy defaults."""
    values = []
    for name in ("UAD_ACTIVATION_MAX_FAILURES", "UAD_ACTIVATION_WINDOW_SECONDS"):
        raw = os.environ.get(name, "").strip()
        if not (raw.isascii() and raw.isdecimal() and len(raw) <= 10 and int(raw) > 0):
            raise CustomerInvitationActivationDenied()
        values.append(int(raw))
    return values[0], values[1]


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


@dataclass(frozen=True)
class CustomerSignup:
    user_account_id: str
    customer_account_id: str
    granted_credits: int
    reason_code: str | None = None


_ALREADY_USED = "introductory_offer_already_used"


def _prior_grant(db, identity):
    # Include invitation activations committed before signup existed. A spent
    # lot is still a grant. Account membership by itself is not grant evidence.
    return db.execute(
        """SELECT g.user_account_id, g.customer_account_id
           FROM entry_users u JOIN (
               SELECT user_account_id, customer_account_id FROM customer_invitation_activations
               UNION ALL
               SELECT user_account_id, customer_account_id FROM customer_signup_grants
           ) g USING(user_account_id)
           WHERE u.workos_user_id=?""",
        (identity.identity_id,),
    ).fetchone()


def complete_customer_signup(
    store, *, identity: SignedInIdentity, onboarding_data: InvitationOnboardingData,
    grant_credits: int, now: datetime,
) -> CustomerSignup:
    """Service boundary. Grant quantity comes from trusted server configuration."""
    if not identity.email_verified or not identity.identity_id.strip() or not identity.email.strip():
        raise CustomerInvitationActivationDenied()
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _initialize(db)
        prior = _prior_grant(db, identity)
        if prior:
            # Reuse an existing account only while still authorized to access it.
            allowed = db.execute(
                """SELECT 1 FROM entry_memberships m JOIN entry_accounts a USING(customer_account_id)
                   WHERE m.user_account_id=? AND m.customer_account_id=?
                     AND m.active=1 AND a.active=1""",
                (prior["user_account_id"], prior["customer_account_id"]),
            ).fetchone()
            if not allowed:
                raise CustomerInvitationActivationDenied(reason_code=_ALREADY_USED)
            return CustomerSignup(prior["user_account_id"], prior["customer_account_id"],
                                  0, _ALREADY_USED)
        pending = db.execute(
            "SELECT expires_at FROM customer_invitations WHERE recipient_email=? AND status=?",
            (identity.email, _PENDING),
        )
        if any(now < datetime.fromisoformat(row["expires_at"]) for row in pending):
            raise CustomerInvitationActivationDenied(reason_code="invitation_required")
        if type(grant_credits) is not int or grant_credits <= 0:
            raise ValueError("Signup requires an approved positive whole number of credits.")
        return _commit_onboarding(db, identity, onboarding_data, now, grant_credits)


def _commit_onboarding(db, identity, data, now, quantity, invitation_id=None):
    """Both callers hold the write lock from eligibility check through commit."""
    if data is None or not data.display_name.strip() or not data.phone_number.strip():
        raise CustomerInvitationActivationDenied()
    information = _validated_account_information(data.account_type, data.account_information)
    if db.execute("SELECT 1 FROM entry_users WHERE workos_user_id=?",
                  (identity.identity_id,)).fetchone():
        raise CustomerInvitationActivationDenied()

    # A new customer may not have visited validation yet. Bootstrap the same
    # ledger tables without executescript, which would commit the outer transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS cv_credit_lots (
        lot_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
        payment_id TEXT NOT NULL,
        remaining INTEGER NOT NULL CHECK (remaining >= 0)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS cv_credit_history (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        document TEXT NOT NULL
    )""")
    user_id, account_id, lot_id = str(uuid4()), str(uuid4()), str(uuid4())
    timestamp = now.isoformat()
    if invitation_id is not None:
        claimed = db.execute(
            "UPDATE customer_invitations SET status='activated' WHERE invitation_id=? AND status=?",
            (invitation_id, _PENDING),
        )
        if claimed.rowcount != 1:
            raise CustomerInvitationActivationDenied()
    db.execute(
        """INSERT INTO entry_users
           (user_account_id, workos_user_id, display_name, internal_phone_number, phone_verified)
           VALUES (?, ?, ?, ?, 0)""",
        (user_id, identity.identity_id, data.display_name.strip(), data.phone_number.strip()),
    )
    db.execute("INSERT INTO entry_accounts(customer_account_id, label, active) VALUES (?, ?, 1)",
               (account_id, information["display_name"]))
    db.execute(
        """INSERT INTO entry_memberships(customer_account_id, user_account_id, role, active)
           VALUES (?, ?, 'owner', 1)""", (account_id, user_id),
    )
    source = f"invitation:{invitation_id}" if invitation_id is not None else f"signup:{user_id}"
    # The legacy lot schema requires a source reference. No payment is captured.
    db.execute(
        "INSERT INTO cv_credit_lots(lot_id, account_id, payment_id, remaining) VALUES (?, ?, ?, ?)",
        (lot_id, account_id, source, quantity),
    )
    db.execute("INSERT INTO cv_credit_history(document) VALUES (?)", (json.dumps({
        "kind": "introductory_credits_granted",
        "source": "invitation" if invitation_id is not None else "signup",
        "invitation_id": invitation_id,
        "customer_account_id": account_id,
        "lot_id": lot_id,
        "quantity": quantity,
        "effective_at": timestamp,
    }),))
    grant = (user_id, account_id, data.account_type, json.dumps(information, sort_keys=True),
             lot_id, quantity, timestamp)
    if invitation_id is None:
        db.execute(
            """INSERT INTO customer_signup_grants
               (user_account_id, customer_account_id, account_type, account_information,
                lot_id, granted_credits, granted_at) VALUES (?, ?, ?, ?, ?, ?, ?)""", grant,
        )
        event = "customer_signup_completed"
        outcome = CustomerSignup(user_id, account_id, quantity)
    else:
        db.execute(
            """INSERT INTO customer_invitation_activations
               (invitation_id, user_account_id, customer_account_id, account_type,
                account_information, lot_id, granted_credits, activated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", (invitation_id, *grant),
        )
        event = "customer_invitation_activated"
        outcome = CustomerInvitationActivation(invitation_id, user_id, account_id, quantity)
    db.execute(
        """INSERT INTO entry_audit(event_type, customer_account_id, actor_id, effective_at)
           VALUES (?, ?, ?, ?)""",
        (event, account_id, user_id, timestamp),
    )
    return outcome


def activate_customer_invitation(
    store,
    *,
    activation_code: str,
    identity: SignedInIdentity,
    now: datetime,
    onboarding_data: InvitationOnboardingData | None = None,
) -> CustomerInvitationActivation:
    """Serialize attempts and commit failed guesses before returning a denial."""
    if not identity.email_verified or not identity.identity_id.strip():
        raise CustomerInvitationActivationDenied()
    limit, seconds = _activation_policy()
    instant = now.timestamp()
    retry = None
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _initialize(db)
        db.execute("""CREATE TABLE IF NOT EXISTS customer_activation_failures (
            identity_id TEXT PRIMARY KEY NOT NULL,
            expires_at REAL NOT NULL,
            failures INTEGER NOT NULL CHECK (failures > 0)
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS customer_activation_expiry
                      ON customer_activation_failures(expires_at)""")
        db.execute("DELETE FROM customer_activation_failures WHERE expires_at <= ?", (instant,))
        state = db.execute(
            "SELECT failures, expires_at FROM customer_activation_failures WHERE identity_id=?",
            (identity.identity_id,),
        ).fetchone()
        if state and state["failures"] >= limit:
            # Do not inspect the credential or extend an existing restriction.
            retry = ceil(state["expires_at"] - instant)
        else:
            row = db.execute(
                """SELECT invitation_id, recipient_email, status, issued_at, expires_at, offered_credits
                   FROM customer_invitations
                   WHERE activation_code_digest=?""",
                (_digest(activation_code or ""),),
            ).fetchone()
            if row is not None and row["recipient_email"] == identity.email:
                if row["status"] == "activated":
                    # Reconstruct the original outcome, even if credits have since been spent.
                    prior = db.execute(
                        """SELECT a.invitation_id, a.user_account_id, a.customer_account_id,
                                  a.granted_credits
                           FROM customer_invitation_activations a
                           JOIN entry_users u USING(user_account_id)
                           WHERE a.invitation_id=? AND u.workos_user_id=?""",
                        (row["invitation_id"], identity.identity_id),
                    ).fetchone()
                    if prior:
                        return CustomerInvitationActivation(**dict(prior))
                elif (row["status"] == _PENDING
                      and datetime.fromisoformat(row["issued_at"]) <= now
                      and now < datetime.fromisoformat(row["expires_at"])):
                    if _prior_grant(db, identity):
                        raise CustomerInvitationActivationDenied(reason_code=_ALREADY_USED)
                    return _commit_onboarding(db, identity, onboarding_data, now,
                                              row["offered_credits"], row["invitation_id"])

            # Only the first failure sets the expiration. Never retain guesses.
            db.execute(
                """INSERT INTO customer_activation_failures(identity_id, expires_at, failures)
                   VALUES (?, ?, 1)
                   ON CONFLICT(identity_id) DO UPDATE SET failures=failures+1""",
                (identity.identity_id, instant + seconds),
            )

    # Raising inside the transaction would roll back the failure counter.
    raise CustomerInvitationActivationDenied(retry_after_seconds=retry)


def revoke_customer_invitation(
    store,
    invitation_id: str,
    *,
    revoked_by: str,
    now: datetime,
) -> None:
    """Revoke a pending invitation. The caller supplies the authorized actor.

    Serialize with activation and retain the first revocation on a retry.
    """
    if not isinstance(revoked_by, str) or not revoked_by.strip():
        raise ValueError("Revocation requires an identified actor.")
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _initialize(db)
        row = db.execute(
            "SELECT status FROM customer_invitations WHERE invitation_id=?",
            (invitation_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Unknown customer invitation.")
        if row["status"] == "revoked":
            return
        if row["status"] != _PENDING:
            raise ValueError("Only a pending customer invitation can be revoked.")

        db.execute("""CREATE TABLE IF NOT EXISTS customer_invitation_revocations (
            invitation_id TEXT PRIMARY KEY REFERENCES customer_invitations(invitation_id),
            revoked_by TEXT NOT NULL,
            revoked_at TEXT NOT NULL
        )""")
        db.execute(
            "UPDATE customer_invitations SET status='revoked' WHERE invitation_id=? AND status=?",
            (invitation_id, _PENDING),
        )
        db.execute(
            """INSERT INTO customer_invitation_revocations(invitation_id, revoked_by, revoked_at)
               VALUES (?, ?, ?)""",
            (invitation_id, revoked_by.strip(), now.isoformat()),
        )
