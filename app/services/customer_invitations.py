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

IT-79R2S3 records operator delivery attempts and replaces the activation
code on recovery. Provider acceptance does not establish receipt. Only a SHA-256 digest of the code is stored, so a recorded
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
import re
import secrets
from urllib.parse import quote
from uuid import uuid4

from app.services.customer_accounts import CustomerAccountRole, _validated_account_information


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
    # This historical key survives retirement of the current verification link.
    db.execute("""CREATE TABLE IF NOT EXISTS appraiser_license_grants (
        issuing_state TEXT NOT NULL,
        license_number TEXT NOT NULL,
        lot_id TEXT NOT NULL UNIQUE REFERENCES customer_signup_grants(lot_id),
        offer_version TEXT NOT NULL,
        PRIMARY KEY (issuing_state, license_number)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS invitation_delivery_names (
        invitation_id TEXT PRIMARY KEY REFERENCES customer_invitations(invitation_id),
        recipient_name TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS invitation_delivery_attempts (
        attempt_id INTEGER PRIMARY KEY,
        invitation_id TEXT NOT NULL REFERENCES customer_invitations(invitation_id),
        operator_id TEXT NOT NULL,
        attempted_at TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN ('sending','failed','uncertain','accepted'))
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS invitation_attempt_order
                  ON invitation_delivery_attempts(invitation_id, attempt_id)""")


def _new_activation_code() -> str:
    raw = secrets.token_hex(6).upper()
    return "-".join(raw[index:index + 4] for index in range(0, len(raw), 4))


def _digest(activation_code: str) -> str:
    return hashlib.sha256(activation_code.encode("utf-8")).hexdigest()


def _message(recipient_email: str, activation_code: str, offered_credits: int,
             expires_at: datetime, recipient_name: str | None = None) -> str:
    # Keep the reviewed name on a single line in the plain-text body.
    name = " ".join((recipient_name or "").split())
    greeting = f"Hello {name},\n\n" if name else ""
    return (
        f"{greeting}You are invited to UAD 3.6 Validation from Dynamic Ontology. "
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
    recipient_name: str | None = None,
) -> CustomerInvitation:
    """Issue to the approved email, using the reviewed name only for the greeting.

    Callers with a reviewed selection pass its matching display name.
    Email-only issuance remains available to existing IT-73 callers.
    """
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
        message=_message(email, activation_code, terms.grant_credits, expires_at, recipient_name),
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
        if recipient_name and recipient_name.strip():
            db.execute(
                "INSERT INTO invitation_delivery_names (invitation_id, recipient_name) VALUES (?, ?)",
                (invitation.invitation_id, " ".join(recipient_name.split())),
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
    terms: CustomerInvitationTerms | None = None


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
    # Existing IT-73 drafts have no terms. Never infer an offer for them.
    db.execute("""CREATE TABLE IF NOT EXISTS invitation_selection_terms (
        selection_id TEXT PRIMARY KEY REFERENCES invitation_recipient_selections(selection_id),
        grant_credits INTEGER NOT NULL CHECK (grant_credits > 0),
        lifetime_us INTEGER NOT NULL CHECK (lifetime_us > 0)
    )""")


def select_invitation_recipients(
    store,
    *,
    membership_list: InvitationMembershipList,
    selected_emails: tuple[str, ...],
    selected_by: str,
    now: datetime,
    terms: CustomerInvitationTerms | None = None,
) -> InvitationRecipientSelection:
    """Record a reviewable selection without issuing or sending invitations.

    Only a list approved for invitation use may be used, and every selected
    address must be on that list, once. When supplied, retain the approved
    terms as of selection. The invitation lifetime starts at issuance.
    """
    if not membership_list.approved_for_invitation:
        raise ValueError("This membership list is not approved for invitation use.")
    if not (selected_by or "").strip():
        raise ValueError("A recipient selection must record who made it.")
    if terms is not None:
        if type(terms.grant_credits) is not int or terms.grant_credits <= 0:
            raise ValueError("The introductory grant must be a positive whole number of credits.")
        if not isinstance(terms.lifetime, timedelta) or terms.lifetime <= timedelta(0):
            raise ValueError("The invitation lifetime must be positive.")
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
        terms=terms,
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
        if terms is not None:
            db.execute(
                "INSERT INTO invitation_selection_terms "
                "(selection_id, grant_credits, lifetime_us) VALUES (?, ?, ?)",
                (selection.selection_id, terms.grant_credits,
                 terms.lifetime // timedelta(microseconds=1)),
            )
    return selection


def review_invitation_selection(store, selection_id: str) -> InvitationRecipientSelection | None:
    """Return a recorded selection for review, or None if it does not exist."""
    with store.connection() as db:
        _initialize_selections(db)
        row = db.execute(
            "SELECT s.*, t.grant_credits, t.lifetime_us "
            "FROM invitation_recipient_selections s "
            "LEFT JOIN invitation_selection_terms t USING (selection_id) "
            "WHERE s.selection_id = ?",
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
        terms=CustomerInvitationTerms(
            grant_credits=row["grant_credits"],
            lifetime=timedelta(microseconds=row["lifetime_us"]),
        ) if row["grant_credits"] is not None else None,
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


@dataclass(frozen=True)
class InvitationDeliveryAttempt:
    invitation_id: str
    operator_id: str
    attempted_at: datetime
    outcome: str


def invitation_delivery_history(store, invitation_id: str) -> tuple[InvitationDeliveryAttempt, ...]:
    """Read attempts in commit order. No activation codes or message bodies."""
    with store.connection() as db:
        _initialize(db)
        rows = db.execute(
            """SELECT invitation_id, operator_id, attempted_at, outcome
               FROM invitation_delivery_attempts WHERE invitation_id=? ORDER BY attempt_id""",
            (invitation_id,),
        )
        return tuple(InvitationDeliveryAttempt(
            row["invitation_id"], row["operator_id"],
            datetime.fromisoformat(row["attempted_at"]), row["outcome"],
        ) for row in rows)


# A crashed sender cannot report its outcome. Allow recovery after this window.
_DELIVERY_LEASE = timedelta(minutes=5)


def _begin_delivery(store, invitation, operator_id, now):
    """Commit the attempt and verifier together before contacting the provider."""
    key = invitation.invitation_id
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _initialize(db)
        row = db.execute(
            """SELECT i.*, n.recipient_name FROM customer_invitations i
               LEFT JOIN invitation_delivery_names n USING (invitation_id)
               WHERE i.invitation_id=?""", (key,),
        ).fetchone()
        if row is None or row["status"] != _PENDING:
            raise ValueError("Delivery requires a pending invitation.")
        expiry = datetime.fromisoformat(row["expires_at"])
        if not datetime.fromisoformat(row["issued_at"]) <= now < expiry:
            raise ValueError("Invitation is outside its delivery period.")
        previous = db.execute(
            """SELECT attempt_id, outcome, attempted_at FROM invitation_delivery_attempts
               WHERE invitation_id=? ORDER BY attempt_id DESC LIMIT 1""", (key,),
        ).fetchone()
        if previous:
            started = datetime.fromisoformat(previous["attempted_at"])
            if now < started or previous["outcome"] == "accepted":
                raise ValueError("This invitation is not eligible for a retry.")
            if previous["outcome"] == "sending":
                if now - started < _DELIVERY_LEASE:
                    raise ValueError("Invitation delivery is already in progress.")
                db.execute(
                    "UPDATE invitation_delivery_attempts SET outcome='uncertain' WHERE attempt_id=?",
                    (previous["attempt_id"],),
                )

        code = invitation.activation_code
        if previous or not code:
            code = _new_activation_code()
            db.execute(
                "UPDATE customer_invitations SET activation_code_digest=? WHERE invitation_id=?",
                (_digest(code), key),
            )
        elif not secrets.compare_digest(_digest(code), row["activation_code_digest"]):
            raise ValueError("Invitation code is no longer current.")

        attempt = db.execute(
            """INSERT INTO invitation_delivery_attempts
               (invitation_id, operator_id, attempted_at, outcome) VALUES (?, ?, ?, 'sending')""",
            (key, operator_id, now.isoformat()),
        ).lastrowid
        recipient = row["recipient_email"]
        body = _message(recipient, code, row["offered_credits"], expiry, row["recipient_name"])
        return attempt, recipient, body


def send_customer_invitation_email(
    invitation: CustomerInvitation,
    *,
    sender: OutboundMailSender,
    onboarding_base_url: str,
    store=None,
    operator_id: str | None = None,
    now: datetime | None = None,
) -> OutboundEmail:
    """The caller authorizes the operator and supplies the trusted site URL.

    Provide store, operator_id and now for tracked delivery and recovery.
    IT-73 callers without this context can only send a freshly issued message.
    """
    base = (onboarding_base_url or "").strip().rstrip("/")
    if not base.startswith(("https://", "http://")):
        raise ValueError("The onboarding base URL must be an http(s) address.")
    if store is None and operator_id is None and now is None:
        if not invitation.activation_code or not invitation.message:
            raise ValueError("Only a freshly issued invitation can be emailed.")
        recipient, body = invitation.recipient_email, invitation.message
        attempt = None
    else:
        if store is None or not (operator_id or "").strip() or now is None:
            raise ValueError("Tracked delivery requires a store, operator and timestamp.")
        attempt, recipient, body = _begin_delivery(store, invitation, operator_id.strip(), now)

    link = f"{base}/invitations/onboard?invitation={quote(invitation.invitation_id)}"
    email = OutboundEmail(
        to=recipient,
        subject="Your invitation to UAD 3.6 Validation",
        body=(
            f"{body}\n\n"
            f"Begin onboarding here: {link}\n\n"
            "Keep your activation code private. You will be asked for it "
            "on your first sign-in.\n"
        ),
    )
    # Never hold a SQLite write lock across provider I/O. Unknown failures
    # may occur after handoff. Keep diagnostic text out of the ledger.
    outcome = "uncertain"
    try:
        sender.send(email)
    except ConnectionRefusedError:
        outcome = "failed"
        raise
    else:
        outcome = "accepted"
    finally:
        if attempt is not None:
            with store.connection() as db:
                db.execute(
                    """UPDATE invitation_delivery_attempts SET outcome=?
                       WHERE attempt_id=? AND outcome='sending'""",
                    (outcome, attempt),
                )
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
    verification_status: str | None = None
    # Stable grant identity, separate from credits added by this request.
    grant_lot_id: str | None = None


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


class RegistryUnavailable(Exception):
    """The registry could not supply verification evidence."""


class InvalidLicense(ValueError):
    """The submitted license could not be matched to the applicant."""


class AppraiserRegistry(Protocol):
    def lookup(self, license_number: str, issuing_state: str) -> dict | None: ...


def _license_key(data, license_pair):
    number, state = license_pair
    if (data.account_type != "solo" or not isinstance(number, str)
            or not number.strip() or not isinstance(state, str)):
        raise InvalidLicense()
    number, state = number.strip(), state.strip().upper()
    if len(state) != 2 or not state.isascii() or not state.isalpha():
        raise InvalidLicense()
    return number, state


def _check_appraiser_license(display_name, number, state, registry):
    """Keep the IT-85 evidence tuple for signup and verification retries."""
    evidence, _ = _matched_appraiser_license(display_name, number, state, registry)
    return evidence


def _matched_appraiser_license(display_name, number, state, registry):
    """Return evidence and the original ASC name from the same validated lookup."""
    if registry is None:
        raise RegistryUnavailable()
    try:
        record = registry.lookup(number, state)
    except OSError:
        raise RegistryUnavailable() from None
    if not isinstance(record, dict):
        raise InvalidLicense()
    name = record.get("name")
    if (record.get("license_number") != number or record.get("issuing_state") != state
            or record.get("status") != "active" or not isinstance(name, str)
            or name.casefold().split() != display_name.casefold().split()):
        raise InvalidLicense()
    reference = record.get("record_reference")
    if not isinstance(reference, str) or not reference.strip():
        raise RegistryUnavailable()
    return (number, state, reference), name


def _signup_grant_lot_id(db, user_id, account_id, license_key) -> str | None:
    """Resolve a verified signup grant inside the same issuance transaction."""
    row = db.execute(
        """SELECT g.lot_id
           FROM customer_signup_grants g
           JOIN appraiser_license_grants l ON l.lot_id = g.lot_id
           WHERE g.user_account_id = ? AND g.customer_account_id = ?
             AND l.license_number = ? AND l.issuing_state = ?""",
        (user_id, account_id, *license_key),
    ).fetchone()
    return row["lot_id"] if row else None


def register_customer_without_offer(
    store, *, identity: SignedInIdentity, onboarding_data: InvitationOnboardingData,
    now: datetime, license_pair: tuple[str | None, str | None] | None = None,
    registry: AppraiserRegistry | None = None, offer: dict | None = None,
) -> CustomerSignup:
    """Ordinary signup is free of grants. Only verified licenses can use an explicit offer."""
    if identity.email_verified is not True or not identity.identity_id.strip() or not identity.email.strip():
        raise CustomerInvitationActivationDenied()
    if not onboarding_data.display_name.strip() or not onboarding_data.phone_number.strip():
        raise ValueError("Name and phone number are required.")
    # Perform external I/O before acquiring the SQLite write lock.
    key = None
    evidence = None
    if license_pair is not None:
        key = _license_key(onboarding_data, license_pair)
        try:
            evidence = _check_appraiser_license(onboarding_data.display_name, *key, registry)
        except RegistryUnavailable:
            # Keep the validated input for an explicit retry. Never infer a match.
            pass
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _initialize(db)
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY REFERENCES entry_users(user_account_id),
            customer_account_id TEXT NOT NULL UNIQUE REFERENCES entry_accounts(customer_account_id),
            account_type TEXT NOT NULL,
            account_information TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
        existing = db.execute(
            """SELECT s.user_account_id, s.customer_account_id
               FROM customer_signup_accounts s
               JOIN entry_users u USING(user_account_id)
               JOIN entry_accounts a USING(customer_account_id)
               JOIN entry_memberships m USING(customer_account_id, user_account_id)
               WHERE u.workos_user_id=? AND a.active=1 AND m.active=1 AND m.role='owner'""",
            (identity.identity_id,),
        ).fetchone()
        if existing:
            account_id = existing["customer_account_id"]
            status = None
            if key:
                args = (account_id, *key)
                if db.execute(
                    "SELECT 1 FROM appraiser_verifications WHERE customer_account_id=? "
                    "AND license_number=? AND issuing_state=?", args,
                ).fetchone():
                    status = "verified"
                elif db.execute(
                    "SELECT 1 FROM pending_appraiser_checks WHERE customer_account_id=? "
                    "AND license_number=? AND issuing_state=?", args,
                ).fetchone():
                    status = "pending"
                else:
                    raise CustomerInvitationActivationDenied()
            user_id = existing["user_account_id"]
            lot_id = None
            if status == "verified":
                lot_id = _signup_grant_lot_id(db, user_id, account_id, key)
            return CustomerSignup(user_id, account_id, 0, "already_registered", status,
                                  grant_lot_id=lot_id)
        pending = db.execute(
            "SELECT expires_at FROM customer_invitations WHERE recipient_email=? COLLATE NOCASE AND status=?",
            (identity.email.strip(), _PENDING),
        )
        if any(now < datetime.fromisoformat(row["expires_at"]) for row in pending):
            raise CustomerInvitationActivationDenied(reason_code="invitation_required")
        # IT-80R2S2: a prior invitation grant may have no signup account row.
        # Keep the denial generic outside the service and leave ownership intact.
        if evidence and offer is not None and _prior_grant(db, identity):
            raise CustomerInvitationActivationDenied(reason_code=_ALREADY_USED)
        signup = _commit_onboarding(db, identity, onboarding_data, now, None)
        if key is None:
            return signup
        granted = 0
        if evidence:
            _save_verification(db, signup.customer_account_id, evidence, now, user_id=signup.user_account_id)
            granted = _grant_verified_license(db, signup.customer_account_id, offer, now)
        else:
            db.execute(
                """INSERT INTO pending_appraiser_checks
                   (customer_account_id, user_account_id, license_number, issuing_state)
                   VALUES (?, ?, ?, ?)""",
                (signup.customer_account_id, signup.user_account_id, *key),
            )
        lot_id = None
        if granted:
            lot_id = _signup_grant_lot_id(
                db, signup.user_account_id, signup.customer_account_id, key,
            )
            if not lot_id:
                raise RuntimeError("Missing grant reference during signup.")
        return CustomerSignup(signup.user_account_id, signup.customer_account_id, granted,
                              verification_status="verified" if evidence else "pending",
                              grant_lot_id=lot_id)


def _save_verification(db, account_id, evidence, now, *, user_id):
    number, state, reference = evidence
    inserted = db.execute(
        """INSERT INTO appraiser_verifications
           (customer_account_id, license_number, issuing_state, verification_date, record_reference)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(issuing_state, license_number) DO NOTHING""",
        (account_id, number, state, now.date().isoformat(), reference),
    )
    if inserted.rowcount != 1:
        raise CustomerInvitationActivationDenied()

    # Solo onboarding already granted owner. Complete the verified owner's
    # roles atomically with the license, without reactivating revoked grants.
    roles = (CustomerAccountRole.BILLING_ADMINISTRATOR, CustomerAccountRole.VALIDATOR,
             CustomerAccountRole.REVIEWER)
    db.executemany(
        """INSERT INTO entry_memberships(customer_account_id, user_account_id, role, active)
           VALUES (?, ?, ?, 1)
           ON CONFLICT(customer_account_id, user_account_id, role) DO NOTHING""",
        [(account_id, user_id, role.value) for role in roles],
    )


def _requires_registration_review(db, account_id):
    # Prior IT-85 signup rows keep their original retry semantics.
    return bool(db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='appraiser_registration_reviews'"
    ).fetchone() and db.execute(
        "SELECT 1 FROM appraiser_registration_reviews WHERE customer_account_id=?",
        (account_id,),
    ).fetchone())


def pending_registration_details(store, account_id, user_id):
    """Return only the signed-in owner's pending browser entry, without writing."""
    with store.connection() as db:
        if not _requires_registration_review(db, account_id):
            return None
        row = db.execute(
            """SELECT p.license_number, p.issuing_state
               FROM pending_appraiser_checks p
               JOIN entry_accounts a USING(customer_account_id)
               JOIN entry_memberships m USING(customer_account_id, user_account_id)
               WHERE p.customer_account_id=? AND p.user_account_id=?
                 AND a.active=1 AND m.active=1 AND m.role='owner'""",
            (account_id, user_id),
        ).fetchone()
        return tuple(row) if row else None


def _pending_owner(db, identity_id, account_id):
    # The direct IT-85 retry must never bypass IT-86's confirmation page.
    if _requires_registration_review(db, account_id):
        raise CustomerInvitationActivationDenied()
    row = db.execute(
        """SELECT u.user_account_id, u.display_name, p.license_number, p.issuing_state
           FROM pending_appraiser_checks p
           JOIN entry_users u USING(user_account_id)
           JOIN entry_accounts a USING(customer_account_id)
           JOIN entry_memberships m USING(customer_account_id, user_account_id)
           WHERE u.workos_user_id=? AND p.customer_account_id=?
             AND a.active=1 AND m.active=1 AND m.role='owner'""",
        (identity_id, account_id),
    ).fetchone()
    if row is None:
        raise CustomerInvitationActivationDenied()
    return tuple(row)


class InvalidIntroductoryOffer(Exception):
    """Configured terms must be explicit and supported by this ledger."""


def _approved_expiration(value):
    """Accept never or an explicit UTC instant with up to microsecond precision."""
    if value == "never":
        return value
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:[.][0-9]{1,6})?(?:Z|[+]00:00)", value
    ):
        raise InvalidIntroductoryOffer()
    try:
        return datetime.fromisoformat(value).isoformat()
    except ValueError:
        raise InvalidIntroductoryOffer() from None


def validated_introductory_offer(offer: object) -> dict:
    """Return an independent snapshot of the supported server-approved terms."""
    if not isinstance(offer, dict):
        raise InvalidIntroductoryOffer()
    quantity = offer.get("grant_credits")
    version = offer.get("version")
    if (type(quantity) is not int or not 0 < quantity <= 2**63 - 1
            or not isinstance(version, str) or not version.strip()
            or offer.get("eligibility") != "verified_appraiser"):
        raise InvalidIntroductoryOffer()

    return {
        "version": version,
        "grant_credits": quantity,
        "eligibility": offer["eligibility"],
        "expiration": _approved_expiration(offer.get("expiration")),
    }


def _grant_verified_license(db, account_id, offer, now):
    """Run inside the verification write transaction. Never use client-supplied terms."""
    if offer is None:
        return 0
    terms = validated_introductory_offer(offer)
    quantity = terms["grant_credits"]
    version = terms["version"]

    row = db.execute(
        """SELECT s.user_account_id, s.account_type, s.account_information,
                  v.license_number, v.issuing_state
           FROM customer_signup_accounts s
           JOIN appraiser_verifications v USING(customer_account_id)
           WHERE s.customer_account_id=?""", (account_id,),
    ).fetchone()
    if row is None:
        raise CustomerInvitationActivationDenied()
    user_id, kind, information, number, state = row
    # BEGIN IMMEDIATE serializes eligibility and issuance. Also keep a unique
    # license key independent of account, identity, offer version and balance.
    if db.execute(
        """SELECT 1 FROM appraiser_license_grants WHERE issuing_state=? AND license_number=?
           UNION ALL SELECT 1 FROM customer_signup_grants WHERE user_account_id=?
           UNION ALL SELECT 1 FROM customer_invitation_activations WHERE user_account_id=?""",
        (state, number, user_id, user_id),
    ).fetchone():
        return 0

    lot_id = str(uuid4())
    timestamp = now.isoformat()
    db.execute(
        """INSERT INTO customer_signup_grants
           (user_account_id, customer_account_id, account_type, account_information,
            lot_id, granted_credits, granted_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (user_id, account_id, kind, information, lot_id, quantity, timestamp),
    )
    db.execute(
        """INSERT INTO appraiser_license_grants
           (issuing_state, license_number, lot_id, offer_version) VALUES (?, ?, ?, ?)""",
        (state, number, lot_id, version),
    )
    db.execute(
        "INSERT INTO cv_credit_lots(lot_id, account_id, payment_id, remaining) VALUES (?, ?, ?, ?)",
        (lot_id, account_id, f"signup:{user_id}", quantity),
    )
    db.execute("INSERT INTO cv_credit_history(document) VALUES (?)", (json.dumps({
        "kind": "introductory_credits_granted", "source": "signup", "invitation_id": None,
        "customer_account_id": account_id, "lot_id": lot_id, "quantity": quantity,
        "effective_at": timestamp, "offer_version": version, "onboarding_event": f"signup:{user_id}",
        # Pin the original terms even if the configured offer later changes.
        **({"expires_at": terms["expiration"]} if terms["expiration"] != "never" else {}),
        "license_number": number, "issuing_state": state,
    }),))
    return quantity


def _registration_owner(db, identity_id, account_id, user_id, name):
    owner = db.execute(
        """SELECT 1 FROM entry_users u
           JOIN entry_memberships m USING(user_account_id)
           JOIN entry_accounts a USING(customer_account_id)
           WHERE u.workos_user_id=? AND u.user_account_id=? AND u.display_name=?
             AND a.customer_account_id=? AND a.active=1 AND m.active=1 AND m.role='owner'""",
        (identity_id, user_id, name, account_id),
    ).fetchone()
    if not owner or not any(
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                   (table,)).fetchone() and db.execute(
            f"SELECT 1 FROM {table} WHERE customer_account_id=? "
            "AND user_account_id=? AND account_type='solo'", (account_id, user_id),
        ).fetchone()
        for table in ("customer_signup_accounts", "customer_invitation_activations",
                      "customer_signup_grants")
    ):
        raise CustomerInvitationActivationDenied()
    pending = db.execute(
        "SELECT user_account_id, license_number, issuing_state FROM pending_appraiser_checks "
        "WHERE customer_account_id=?", (account_id,),
    ).fetchone()
    if pending and pending[0] != user_id:
        raise CustomerInvitationActivationDenied()
    return list(pending) if pending else None


def _save_registration_outage(store, owner, pending, number, state):
    """Record only retry input, never a match, confirmation or grant."""
    account_id = owner["account_id"]
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if (_registration_owner(db, **owner) != pending or db.execute(
                "SELECT 1 FROM appraiser_verifications WHERE customer_account_id=?",
                (account_id,),
        ).fetchone()):
            raise CustomerInvitationActivationDenied()
        # The marker contains no duplicate license data. Confirmation deletes
        # the pending row and its marker together via the cascading foreign key.
        db.execute("""CREATE TABLE IF NOT EXISTS appraiser_registration_reviews (
            customer_account_id TEXT PRIMARY KEY NOT NULL
                REFERENCES pending_appraiser_checks(customer_account_id) ON DELETE CASCADE
        )""")
        db.execute(
            """INSERT INTO pending_appraiser_checks
               (customer_account_id, user_account_id, license_number, issuing_state)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(customer_account_id) DO UPDATE SET
                   license_number=excluded.license_number, issuing_state=excluded.issuing_state""",
            (account_id, owner["user_id"], number, state),
        )
        db.execute(
            """INSERT INTO appraiser_registration_reviews(customer_account_id)
               VALUES (?) ON CONFLICT(customer_account_id) DO NOTHING""",
            (account_id,),
        )


def _lookup_registration(store, owner, pending, registry, number, state):
    try:
        return _matched_appraiser_license(owner["name"], number, state, registry)
    except RegistryUnavailable:
        _save_registration_outage(store, owner, pending, number, state)
        raise


class RegistrationLicenseConflict(CustomerInvitationActivationDenied):
    """A matched license cannot be assigned to the requesting account."""


def _require_available_registration(db, account_id, number, state):
    # Never retrieve identifying information about the other account.
    if db.execute(
        """SELECT 1 FROM appraiser_verifications
           WHERE issuing_state=? AND license_number=? AND customer_account_id<>?""",
        (state, number, account_id),
    ).fetchone():
        raise RegistrationLicenseConflict()


def review_appraiser_registration(store, *, owner, registry, number, state):
    """Keep prior pending input unless the new lookup cannot complete."""
    with store.connection() as db:
        pending = _registration_owner(db, **owner)
    evidence, registry_name = _lookup_registration(store, owner, pending, registry, number, state)
    # Require a valid ASC match before disclosing a registration refusal.
    with store.connection() as db:
        if _registration_owner(db, **owner) != pending:
            raise CustomerInvitationActivationDenied()
        _require_available_registration(db, owner["account_id"], number, state)
    return {"evidence": list(evidence), "pending": pending, "registry_name": registry_name}


def confirm_appraiser_registration(store, *, owner, registry, review, now, offer):
    """Recheck the displayed evidence and serialize verification and issuance."""
    account_id = owner["account_id"]
    number, state, reference = review["evidence"]

    def already_confirmed(db):
        pending = _registration_owner(db, **owner)
        verified = db.execute(
            "SELECT license_number, issuing_state, record_reference "
            "FROM appraiser_verifications WHERE customer_account_id=?", (account_id,),
        ).fetchone()
        if verified:
            if tuple(verified) != (number, state, reference):
                raise CustomerInvitationActivationDenied()
            return True
        if pending != review["pending"]:
            raise CustomerInvitationActivationDenied()
        # Also runs inside BEGIN IMMEDIATE to cover a concurrent registration.
        _require_available_registration(db, account_id, number, state)
        return False

    with store.connection() as db:
        if already_confirmed(db):
            return 0
    evidence, registry_name = _lookup_registration(
        store, owner, review["pending"], registry, number, state,
    )
    if evidence != (number, state, reference) or registry_name != review.get("registry_name"):
        raise InvalidLicense()
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if already_confirmed(db):
            return 0
        _initialize(db)
        _save_verification(db, account_id, evidence, now, user_id=owner["user_id"])
        granted = _grant_verified_license(db, account_id, offer, now)
        db.execute("DELETE FROM pending_appraiser_checks WHERE customer_account_id=?", (account_id,))
        return granted


def retry_appraiser_verification(store, *, identity_id, account_id, registry, now, offer=None):
    with store.connection() as db:
        original = _pending_owner(db, identity_id, account_id)
    _, name, number, state = original
    evidence = _check_appraiser_license(name, number, state, registry)
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        # Membership, applicant data or pending status may change during lookup.
        if _pending_owner(db, identity_id, account_id) != original:
            raise CustomerInvitationActivationDenied()
        _initialize(db)
        _save_verification(db, account_id, evidence, now, user_id=original[0])
        granted = _grant_verified_license(db, account_id, offer, now)
        db.execute("DELETE FROM pending_appraiser_checks WHERE customer_account_id=?", (account_id,))
        return granted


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
    if quantity is None and invitation_id is None:
        db.execute(
            """INSERT INTO customer_signup_accounts
               (user_account_id, customer_account_id, account_type, account_information, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (user_id, account_id, data.account_type, json.dumps(information, sort_keys=True), timestamp),
        )
        db.execute(
            """INSERT INTO entry_audit(event_type, customer_account_id, actor_id, effective_at)
               VALUES ('customer_signup_completed', ?, ?, ?)""",
            (account_id, user_id, timestamp),
        )
        return CustomerSignup(user_id, account_id, 0)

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
    expected_invitation_id: str | None = None,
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
            # Bind browser activation to the invitation the customer opened.
            # Mismatches follow the same attempt limits as incorrect codes.
            if (row is not None and row["recipient_email"] == identity.email
                    and (expected_invitation_id is None
                         or row["invitation_id"] == expected_invitation_id)):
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
