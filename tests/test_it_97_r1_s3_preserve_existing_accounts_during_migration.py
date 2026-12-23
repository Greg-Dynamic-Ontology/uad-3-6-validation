"""IT-97R1S3: Preserve existing accounts during migration."""

import sqlite3
from contextlib import closing

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_authorization import CustomerAccountActivity, authorize_customer_activity
from app.services.customer_accounts import CustomerAccountMembership, CustomerAccountRole


def _access_snapshot(db):
    rows = db.execute(
        "SELECT customer_account_id, user_account_id, role, active "
        "FROM entry_memberships ORDER BY user_account_id"
    ).fetchall()
    memberships = [
        CustomerAccountMembership(user, CustomerAccountRole(role), bool(active), account)
        for account, user, role, active in rows
    ]
    return memberships, [
        authorize_customer_activity(member, target, activity).result
        for member in memberships
        for target in ("existing", "unrelated")
        for activity in CustomerAccountActivity
    ]


def test_preserve_existing_accounts_during_migration(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    roles = ("owner", "billing administrator", "validator", "reviewer")
    # Seed the pre-persona tables before any current startup migrations run.
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE entry_accounts (
                customer_account_id TEXT PRIMARY KEY, label TEXT, active INTEGER);
            CREATE TABLE entry_users (
                user_account_id TEXT PRIMARY KEY, workos_user_id TEXT UNIQUE,
                display_name TEXT, internal_phone_number TEXT, phone_verified INTEGER);
            CREATE TABLE entry_memberships (
                customer_account_id TEXT, user_account_id TEXT, role TEXT, active INTEGER,
                PRIMARY KEY (customer_account_id, user_account_id, role));
            INSERT INTO entry_accounts VALUES ('existing', 'Legacy account', 1);
        """)
        for index, role in enumerate(roles):
            db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, 1)",
                       (f"user-{index}", f"identity-{index}", role, "12025550123"))
            db.execute("INSERT INTO entry_memberships VALUES ('existing', ?, ?, 1)",
                       (f"user-{index}", role))
        before = _access_snapshot(db)

    store = CustomerValidationStore(path)
    with store.connection() as db:
        assert _access_snapshot(db) == before
        assert [tuple(row) for row in db.execute("SELECT * FROM entry_accounts")] == [
            ("existing", "Legacy account", 1)
        ]
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("appraiser_verifications", "customer_signup_grants", "appraiser_license_grants"):
            if table in tables:
                assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0

    for member in before[0]:
        assert not store.list_persona_assignments(member.human_user_id)
