"""IS-5R3S3: Recover interrupted activation without partial entitlement.

Exercise the real service and SQLite transaction against a temporary file.
RAISE(FAIL) leaves prior writes for the service to roll back. A deferred
foreign key in the last case allows all writes and fails at commit.
"""

from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as invitations
from app.services.account_cycle_validation import CycleStore


def _snapshot():
    tables = (
        "customer_invitations", "customer_invitation_activations", "customer_signup_grants",
        "entry_users", "entry_accounts", "entry_memberships", "entry_audit",
        "cv_credit_lots", "cv_credit_history",
    )
    with CustomerValidationStore().connection() as db:
        return {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in tables
        }


@pytest.mark.parametrize("stage", ["entry_accounts", "cv_credit_history", "commit"])
def test_is_5_r3_s3_recover_interrupted_activation_without_partial_entitlement(
    tmp_path, monkeypatch, stage
):
    path = tmp_path / "is5-r3s3.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_ACTIVATION_MAX_FAILURES", "5")
    monkeypatch.setenv("UAD_ACTIVATION_WINDOW_SECONDS", "60")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    CycleStore(store).initialize()
    issued = datetime(2027, 5, 3, 10, tzinfo=timezone.utc)
    attempted = issued + timedelta(days=1)
    retried = attempted + timedelta(seconds=10)
    identity = invitations.SignedInIdentity("user_is5r3s3", "recipient@example.test", True)
    data = invitations.InvitationOnboardingData(
        display_name="Test Appraiser", phone_number="12025550173", account_type="solo",
        account_information={
            "display_name": "Test Appraisal", "primary_contact_name": "Test Appraiser",
            "primary_contact_email": identity.email,
        },
    )
    terms = invitations.CustomerInvitationTerms(grant_credits=8, lifetime=timedelta(days=6))
    admin = "is5-r3s3-admin"
    invitation = invitations.issue_customer_invitation(
        store, recipient_email=identity.email, issued_by=admin, terms=terms, now=issued,
    )
    assert invitation.activation_code and invitation.status == "pending"
    assert retried + timedelta(minutes=1) < invitation.expires_at
    before = _snapshot()
    assert len(before["customer_invitations"]) == 1
    assert all(not rows for name, rows in before.items() if name != "customer_invitations")

    def activate(when):
        return invitations.activate_customer_invitation(
            CustomerValidationStore(), activation_code=invitation.activation_code,
            identity=identity, now=when, onboarding_data=data,
        )

    with store.connection() as db:
        if stage == "commit":
            assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            db.execute("CREATE TABLE fault_parent(id INTEGER PRIMARY KEY)")
            db.execute("""CREATE TABLE fault_child(
                parent_id INTEGER REFERENCES fault_parent(id) DEFERRABLE INITIALLY DEFERRED
            )""")
            db.execute("""CREATE TRIGGER interrupt_activation AFTER INSERT ON entry_audit
                WHEN NEW.event_type = 'customer_invitation_activated'
                BEGIN INSERT INTO fault_child VALUES (1); END""")
            expected_error = "FOREIGN KEY constraint failed"
        else:
            db.execute(f"""CREATE TRIGGER interrupt_activation AFTER INSERT ON {stage}
                BEGIN SELECT RAISE(FAIL, 'IS5 injected interruption'); END""")
            expected_error = "IS5 injected interruption"

    with pytest.raises(sqlite3.IntegrityError, match=expected_error):
        activate(attempted)

    # Reopen before removing the fault. No test cleanup can mask a partial commit.
    assert _snapshot() == before, f"IS-5R3S3: partial activation survived failure at {stage}"
    assert CustomerValidationStore().user_for_identity(identity.identity_id) is None
    with store.connection() as db:
        db.execute("DROP TRIGGER interrupt_activation")

    outcome = activate(retried)
    uid, account = outcome.user_account_id, outcome.customer_account_id
    assert uid and account
    assert outcome.invitation_id == invitation.invitation_id
    assert outcome.granted_credits == terms.grant_credits
    reopened = CustomerValidationStore()
    recorded = invitations.find_customer_invitation(reopened, invitation.invitation_id)
    assert recorded.status == "activated" and recorded.activated_by == uid
    assert recorded.issued_by == admin and recorded.issued_at == issued
    assert recorded.recipient_email == identity.email
    assert reopened.user_for_identity(identity.identity_id)["user_account_id"] == uid
    assert CycleStore(reopened).available_credits(account) == terms.grant_credits

    after = _snapshot()
    assert len(after["entry_users"]) == len(after["entry_accounts"]) == 1
    assert after["entry_accounts"][0]["customer_account_id"] == account
    assert after["entry_accounts"][0]["active"] == 1
    assert any(m["role"] == "owner" and m["active"] and m["user_account_id"] == uid
               and m["customer_account_id"] == account for m in after["entry_memberships"])
    assert not after["customer_signup_grants"]
    activation, = after["customer_invitation_activations"]
    lot, = after["cv_credit_lots"]
    event, = after["cv_credit_history"]
    grant = json.loads(event["document"])
    assert activation["invitation_id"] == grant["invitation_id"] == invitation.invitation_id
    assert activation["user_account_id"] == uid
    assert activation["customer_account_id"] == grant["customer_account_id"] == lot["account_id"] == account
    assert activation["lot_id"] == grant["lot_id"] == lot["lot_id"]
    assert activation["granted_credits"] == grant["quantity"] == lot["remaining"] == terms.grant_credits
    assert grant["kind"] == "introductory_credits_granted" and grant["source"] == "invitation"
    assert datetime.fromisoformat(grant["effective_at"]) == retried
    assert datetime.fromisoformat(activation["activated_at"]) == retried
    audit, = [e for e in after["entry_audit"] if e["event_type"] == "customer_invitation_activated"]
    assert audit["actor_id"] == uid and audit["customer_account_id"] == account

    assert activate(retried + timedelta(minutes=1)) == outcome
    assert _snapshot() == after, "IS-5R3S3: replay changed the recovered onboarding or grant"
