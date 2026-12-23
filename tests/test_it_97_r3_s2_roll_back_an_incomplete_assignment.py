"""IT-97R3S2: Roll back an incomplete assignment."""

import socket
import sqlite3
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore


def test_roll_back_an_incomplete_assignment(tmp_path, monkeypatch):
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    store = CustomerValidationStore(tmp_path / "assignments.sqlite3")
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES ('A', 'Client A', 1)")
        db.executemany("INSERT INTO entry_users VALUES (?, ?, ?, '12025550123', 1)", [
            ("admin", "identity-admin", "Administrator"),
            ("target", "identity-target", "Existing user"),
        ])
        db.execute("INSERT INTO persona_assignments VALUES ('admin', 'access_administrator', 'A', 1)")
        db.execute("INSERT INTO account_permission_grants VALUES ('admin', 'A', 'test:manage_access', 1)")
        # ABORT fails just the audit statement. The store must roll back prior writes.
        db.execute("""CREATE TRIGGER reject_assignment_audit
                      BEFORE INSERT ON persona_assignment_audit
                      WHEN NEW.user_account_id='target'
                      BEGIN
                          SELECT RAISE(ABORT, 'forced assignment audit failure');
                      END""")

    # Guard against direct GraphDB publication as well as queued publication.
    connect = Mock(side_effect=AssertionError("Unexpected outbound connection"))
    monkeypatch.setattr(socket.socket, "connect", connect)
    with pytest.raises(sqlite3.IntegrityError, match="forced assignment audit failure"):
        store.assign_persona(actor_id="admin", user_account_id="target",
                             persona_code="amc_administrator", scope="A")

    with store.connection() as db:
        rows = db.execute("SELECT user_account_id, persona_code, scope, active FROM persona_assignments")
        assert [tuple(row) for row in rows] == [("admin", "access_administrator", "A", 1)]
        assert db.execute("SELECT 1 FROM persona_assignment_audit").fetchone() is None
        assert db.execute("SELECT 1 FROM persona_rdf_outbox").fetchone() is None
    connect.assert_not_called()
