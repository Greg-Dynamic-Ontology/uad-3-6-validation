"""IT-97R2S4: Prevent self-escalation by an authorized access administrator."""

import pytest
from fastapi import HTTPException, Request

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


def test_prevent_self_escalation(billing_client, monkeypatch, tmp_path):
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    with store.connection() as db:
        db.execute("INSERT INTO persona_assignments VALUES (?, 'access_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, 'test:manage_access', 1)",
                   (USER_ID, ACCOUNT_ID))
        prior_event = db.execute("SELECT COALESCE(MAX(event_id), 0) FROM entry_audit").fetchone()[0]

    def access_snapshot():
        request = Request({"type": "http", "headers": []})
        entry.require_account_permission(request, customer_account_id=ACCOUNT_ID,
                                         permission="manage_access")
        with pytest.raises(HTTPException) as denied:
            entry.require_account_permission(request, customer_account_id=ACCOUNT_ID,
                                             permission="issue_refund")
        assert denied.value.status_code == 403
        with store.connection() as db:
            return {
                table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("account_permission_grants", "entry_memberships", "persona_assignments")
            }

    before = access_snapshot()
    response = billing_client.post(
        "/account/permissions",
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
        json={"customer_account_id": ACCOUNT_ID, "target_user_id": USER_ID,
              "permission": "issue_refund"},
    )
    assert response.status_code == 403, response.text
    assert access_snapshot() == before

    with store.connection() as db:
        events = db.execute(
            """SELECT actor_id, customer_account_id, effective_at FROM entry_audit
               WHERE event_id > ? AND event_type = 'self_escalation_denied'""",
            (prior_event,),
        ).fetchall()
    event, = events
    assert event["actor_id"] == USER_ID
    assert event["customer_account_id"] == ACCOUNT_ID
    assert event["effective_at"]
