"""IT-97R3S1: Record a scoped assignment atomically."""

from datetime import datetime, timezone

from app.adapters.customer_validation_store import CustomerValidationStore


def test_record_a_scoped_assignment_atomically(tmp_path, monkeypatch):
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

    # This isolated database has one writer. Observe commits from a separate connection.
    with store.connection() as observer:
        version = observer.execute("PRAGMA data_version").fetchone()[0]
        start = datetime.now(timezone.utc).replace(microsecond=0)
        store.assign_persona(actor_id="admin", user_account_id="target",
                             persona_code="amc_administrator", scope="A")
        end = datetime.now(timezone.utc)
        assert observer.execute("PRAGMA data_version").fetchone()[0] == version + 1

        assignment = ("target", "amc_administrator", "A")
        rows = observer.execute("""SELECT user_account_id, persona_code, scope, active
                                   FROM persona_assignments WHERE user_account_id='target'""")
        assert [tuple(row) for row in rows] == [(*assignment, 1)]
        event, = observer.execute("""SELECT actor_id, effective_at, action, user_account_id,
                                            persona_code, scope FROM persona_assignment_audit""")
        assert event["actor_id"] == "admin"
        assert start <= datetime.fromisoformat(event["effective_at"]) <= end
        assert event[2:] == ("assign", *assignment)
        updates = observer.execute("""SELECT user_account_id, persona_code, scope, status
                                      FROM persona_rdf_outbox""")
        assert [tuple(row) for row in updates] == [(*assignment, "pending")]
        for table in ("entry_memberships", "account_permission_grants"):
            assert observer.execute(
                f"SELECT 1 FROM {table} WHERE user_account_id='target'"
            ).fetchone() is None
