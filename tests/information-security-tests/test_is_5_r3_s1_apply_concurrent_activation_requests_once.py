"""IS-5R3S1: Apply concurrent activation requests once.

Use the IT-73R3S2 service contract with an already verified WorkOS identity.
Identical submissions are retries of the same activation. A single durable
grant must survive reopening the store. All limits and terms are test-only.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations
from app.services.account_cycle_validation import CycleStore


def test_is_5_r3_s1_apply_concurrent_activation_requests_once(tmp_path, monkeypatch):
    path = tmp_path / "is5-r3s1.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_ACTIVATION_MAX_FAILURES", "5")
    monkeypatch.setenv("UAD_ACTIVATION_WINDOW_SECONDS", "60")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    CycleStore(store).initialize()

    issued_at = datetime(2027, 5, 3, 10, tzinfo=timezone.utc)
    submitted_at = issued_at + timedelta(days=1)
    identity = invitations.SignedInIdentity(
        identity_id="user_is5r3s1", email="recipient.is5r3s1@example.test",
        email_verified=True,
    )
    terms = invitations.CustomerInvitationTerms(grant_credits=8, lifetime=timedelta(days=6))
    invitation = invitations.issue_customer_invitation(
        store, recipient_email=identity.email, issued_by="is5-r3s1-admin",
        terms=terms, now=issued_at,
    )
    assert invitation.status == "pending" and invitation.activation_code
    assert submitted_at + timedelta(minutes=2) < invitation.expires_at
    assert store.user_for_identity(identity.identity_id) is None
    with store.connection() as db:
        for table in ("entry_accounts", "entry_memberships", "cv_credit_lots", "cv_credit_history"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0

    workers = 4
    ready = Barrier(workers, timeout=15)

    def activate(when, *, concurrent=False):
        # Separate store instances open independent connections to the same file.
        request_store = CustomerValidationStore()
        assert request_store.path == path.resolve()
        data = invitations.InvitationOnboardingData(
            display_name="Invited Appraiser",
            phone_number="12025550173",
            account_type="solo",
            account_information={
                "display_name": "IS-5R3S1 Appraisal",
                "primary_contact_name": "Invited Appraiser",
                "primary_contact_email": identity.email,
            },
        )
        if concurrent:
            ready.wait()
        return invitations.activate_customer_invitation(
            request_store, activation_code=invitation.activation_code,
            identity=identity, onboarding_data=data, now=when,
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        requests = [pool.submit(activate, submitted_at, concurrent=True) for _ in range(workers)]
    # Propagate worker exceptions. A denial, database error or stub is not success.
    results = [request.result() for request in requests]
    outcome = results[0]
    assert outcome.invitation_id == invitation.invitation_id
    assert outcome.user_account_id and outcome.customer_account_id
    assert outcome.granted_credits == terms.grant_credits
    assert all(result == outcome for result in results), "Concurrent retries returned different outcomes"

    def durable_state():
        reopened = CustomerValidationStore()
        recorded = invitations.find_customer_invitation(reopened, invitation.invitation_id)
        assert recorded is not None and recorded.status == "activated"
        assert recorded.activated_by == outcome.user_account_id
        assert recorded.recipient_email == identity.email
        user_id = outcome.user_account_id
        account_id = outcome.customer_account_id
        with reopened.connection() as db:
            assert db.execute("SELECT COUNT(*) FROM customer_invitations").fetchone()[0] == 1
            assert [tuple(row) for row in db.execute(
                "SELECT user_account_id, workos_user_id FROM entry_users"
            )] == [(user_id, identity.identity_id)]
            assert [tuple(row) for row in db.execute(
                "SELECT customer_account_id, active FROM entry_accounts"
            )] == [(account_id, 1)]
            assert db.execute(
                """SELECT COUNT(*) FROM entry_memberships WHERE customer_account_id=?
                   AND user_account_id=? AND role='owner' AND active=1""",
                (account_id, user_id),
            ).fetchone()[0] == 1
            lots = [tuple(row) for row in db.execute(
                "SELECT lot_id, account_id, remaining FROM cv_credit_lots"
            )]
            assert len(lots) == 1, "IS-5R3S1: expected exactly one introductory grant"
            assert lots[0][0] and lots[0][1:] == (account_id, terms.grant_credits)
            history = [tuple(row) for row in db.execute(
                "SELECT * FROM cv_credit_history ORDER BY event_id"
            )]
        assert CycleStore(reopened).available_credits(account_id) == terms.grant_credits
        return recorded, lots, history

    committed = durable_state()
    retry = activate(submitted_at + timedelta(minutes=2))
    assert retry == outcome, "A later retry must return the original activation outcome"
    assert durable_state() == committed, "Retry altered the invitation, grant or credit history"
