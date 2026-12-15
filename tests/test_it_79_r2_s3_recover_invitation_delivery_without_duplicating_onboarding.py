"""IT-79R2S3: Recover invitation delivery without duplicating onboarding.

An authorized operator is a precondition. Exercise the IT-73 mail port
after discarding the freshly issued invitation. Proposed service extension:
send_customer_invitation_email accepts store, operator_id and now.
invitation_delivery_history(store, invitation_id) returns attempts in order
with invitation_id, operator_id and outcome attributes. A successful handoff
means 'accepted', never proof that the recipient received a message.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from inspect import signature
import re

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as service


ISSUED = datetime(2027, 1, 4, 9, 0, tzinfo=timezone.utc)
EMAIL = "prospect-793@example.test"
BASE = "https://uad.example.test"
ADMIN = "authorized-issuer"
OPERATOR = "authorized-recovery-operator"


class MailPort:
    """Simulate failure before acceptance or a lost acknowledgment after it."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = 0
        self.accepted = []

    def send(self, message):
        self.calls += 1
        if self.outcome == "failed":
            raise ConnectionRefusedError("Synthetic provider refused connection")
        self.accepted.append(message)
        if self.outcome == "uncertain":
            raise TimeoutError("Synthetic acknowledgment timeout")


def send(store, invitation, port, actor, now):
    # Run the original sender on the RED baseline. All retry, ledger and
    # history expectations below apply regardless of the sender signature.
    sender = service.send_customer_invitation_email
    context = {"store": store, "operator_id": actor, "now": now}
    if "store" not in signature(sender).parameters:
        context = {}
    sender(invitation, sender=port, onboarding_base_url=BASE, **context)


def check_pending(store, invitation_id):
    saved = service.find_customer_invitation(store, invitation_id)
    assert saved is not None
    assert saved.invitation_id == invitation_id
    assert saved.recipient_email == EMAIL
    assert saved.issued_by == ADMIN
    assert saved.issued_at == ISSUED
    assert saved.expires_at == ISSUED + timedelta(days=14)
    assert saved.offered_credits == 7
    assert saved.status == "pending" and saved.activated_by is None
    assert saved.activation_code is None and not saved.message
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM customer_invitations").fetchone()[0] == 1
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        for table in ("entry_users", "entry_accounts", "entry_memberships",
                      "customer_invitation_activations", "customer_signup_grants",
                      "cv_credit_lots", "cv_credit_history"):
            if table in tables:
                assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), (
                    f"IT-79R2S3: delivery unexpectedly wrote to {table}"
                )
    return saved


@pytest.mark.parametrize("outcome", ["failed", "uncertain"])
def test_it_79_r2_s3_recover_invitation_delivery_without_duplicating_onboarding(
    tmp_path, monkeypatch, outcome,
):
    path = tmp_path / "delivery.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    invitation = service.issue_customer_invitation(
        store, recipient_email=EMAIL, recipient_name="Casey Morgan",
        issued_by=ADMIN, now=ISSUED,
        terms=service.CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)),
    )
    invitation_id = invitation.invitation_id
    first = MailPort(outcome)
    try:
        send(store, invitation, first, ADMIN, ISSUED + timedelta(minutes=1))
    except (ConnectionRefusedError, TimeoutError):
        # Both propagation and a recorded failure result are acceptable.
        pass
    assert first.calls == 1
    assert len(first.accepted) == (1 if outcome == "uncertain" else 0)
    del invitation, first, store

    # A different operator has only the saved invitation, never the old code.
    reopened = CustomerValidationStore(path=path)
    pending = check_pending(reopened, invitation_id)
    retry = MailPort("accepted")
    try:
        send(reopened, pending, retry, OPERATOR, ISSUED + timedelta(hours=1))
    except ValueError as exc:
        if "Only a freshly issued invitation" not in str(exc):
            raise
        pytest.fail(
            f"IT-79R2S3: cannot retry {outcome} delivery from the recorded invitation. "
            "The sender requires the original in-memory activation code.",
            pytrace=False,
        )
    assert retry.calls == 1 and len(retry.accepted) == 1
    message = retry.accepted[0]
    assert message.to == EMAIL
    assert re.findall(r"https?://\S+", message.body) == [
        f"{BASE}/invitations/onboard?invitation={invitation_id}"
    ]
    assert "Casey Morgan" in message.body
    assert "7 introductory form credits" in message.body

    reader = CustomerValidationStore(path=path)
    check_pending(reader, invitation_id)
    # An actionable retry must match the current verifier without persisting
    # a plaintext code. The test does not require recovering the original.
    match = re.search(r"activation code\s+([A-Z0-9-]+)", message.body, re.I)
    if not match:
        pytest.fail("IT-79R2S3: retry omitted the activation code")
    code = match.group(1)
    with reader.connection() as db:
        verifier = db.execute(
            "SELECT activation_code_digest FROM customer_invitations WHERE invitation_id=?",
            (invitation_id,),
        ).fetchone()[0]
        if sha256(code.encode()).hexdigest() != verifier:
            pytest.fail("IT-79R2S3: retry code does not match the pending invitation")
        if any(code in line for line in db.iterdump()):
            pytest.fail("IT-79R2S3: plaintext activation code persisted")

    history = getattr(service, "invitation_delivery_history", None)
    assert callable(history), "IT-79R2S3: missing durable delivery history"
    attempts = list(history(reader, invitation_id))
    assert [(a.invitation_id, a.operator_id, a.outcome) for a in attempts] == [
        (invitation_id, ADMIN, outcome),
        (invitation_id, OPERATOR, "accepted"),
    ], "IT-79R2S3: preserve both outcomes without claiming unverified receipt"
