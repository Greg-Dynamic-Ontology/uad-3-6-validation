"""IT-97R3S3: Enforce revocation while GraphDB is offline."""

import errno
import socket

import pytest
from fastapi import HTTPException, Request

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


def test_enforce_revocation_while_graphdb_is_offline(billing_client, monkeypatch, tmp_path):
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES ('admin', 'identity-admin', 'Admin', '12025550123', 1)")
        db.execute("INSERT INTO entry_accounts VALUES ('other', 'Other client', 1)")
        for user, scope in (("admin", ACCOUNT_ID), (USER_ID, ACCOUNT_ID), (USER_ID, "other")):
            db.execute("INSERT INTO persona_assignments VALUES (?, 'access_administrator', ?, 1)",
                       (user, scope))
            db.execute("INSERT INTO account_permission_grants VALUES (?, ?, 'test:manage_access', 1)",
                       (user, scope))

    def check_access(scope):
        return entry.require_account_permission(
            Request({"type": "http", "headers": []}),
            customer_account_id=scope, permission="manage_access",
        )

    def unrelated_grants():
        with store.connection() as db:
            return [tuple(row) for row in db.execute(
                """SELECT * FROM account_permission_grants
                   WHERE user_account_id != ? OR customer_account_id != ? OR permission != ?
                   ORDER BY user_account_id, customer_account_id, permission""",
                (USER_ID, ACCOUNT_ID, "test:manage_access"),
            )]

    def offline(*args, **kwargs):
        raise ConnectionRefusedError("GraphDB offline")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", lambda *args: errno.ECONNREFUSED)
    assert check_access(ACCOUNT_ID) == check_access("other") == USER_ID
    before = unrelated_grants()
    store.revoke_persona(actor_id="admin", user_account_id=USER_ID,
                         persona_code="access_administrator", scope=ACCOUNT_ID)

    with pytest.raises(HTTPException) as denied:
        check_access(ACCOUNT_ID)
    assert denied.value.status_code == 403
    assert check_access("other") == USER_ID
    assert unrelated_grants() == before

    with store.connection() as db:
        target = (USER_ID, "access_administrator", ACCOUNT_ID)
        assert db.execute("""SELECT active FROM persona_assignments
                             WHERE user_account_id=? AND persona_code=? AND scope=?""",
                          target).fetchone()[0] == 0
        events = db.execute(
            """SELECT a.actor_id, a.action, o.status FROM persona_assignment_audit a
               JOIN persona_rdf_outbox o USING (event_id, user_account_id, persona_code, scope)
               WHERE a.user_account_id=? AND a.persona_code=? AND a.scope=?""", target,
        )
        assert [tuple(row) for row in events] == [("admin", "revoke", "pending")]
