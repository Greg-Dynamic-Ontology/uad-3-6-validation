"""IT-99R7S2. Real SQLite, synthetic accounts and an offline protected archive."""
from contextlib import closing
import sqlite3

import pytest

from app import railway_storage
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "customer.sqlite3"
    store = CustomerValidationStore(path)
    CycleStore(store).initialize()
    # Keep committed records in the WAL while the snapshot is taken.
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        db.executescript("""
            INSERT INTO entry_accounts VALUES ('client', 'Original', 1);
            INSERT INTO cv_credit_history(document) VALUES
                ('{"account_id":"client","quantity":10}'),
                ('{"account_id":"client","quantity":20}');
            CREATE TABLE cv_credit_publication_receipts (
                repository_url TEXT NOT NULL, graph_iri TEXT NOT NULL,
                event_id INTEGER NOT NULL, verified_at TEXT NOT NULL,
                PRIMARY KEY (repository_url, graph_iri, event_id));
            INSERT INTO cv_credit_publication_receipts VALUES
                ('https://rdf.invalid', 'urn:ledger', 1, '2026-01-01T00:00:00Z');
        """)
        yield path


def records(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return (
            db.execute("SELECT * FROM entry_accounts").fetchall(),
            db.execute("SELECT * FROM cv_credit_history ORDER BY event_id").fetchall(),
            db.execute("SELECT * FROM cv_credit_publication_receipts").fetchall(),
        )


@pytest.mark.parametrize("failure", [
    None, "backup", "restore", "account", "ledger", "pending-publication",
], ids=["verified", "backup-failed", "restore-failed", "account-changed",
        "ledger-changed", "wrong-event-acknowledged"])
def test_require_a_recoverable_backup_before_a_data_migration(source, failure):
    before = records(source)
    events = []
    archive = {}
    key = ("production", "schema-v7")

    def protect(*, environment, revision, snapshot):
        events.append("backup")
        assert snapshot != source and not snapshot.samefile(source)
        if failure == "backup":
            raise OSError("Protected archive unavailable")
        # Immutable bytes model a write-once protected storage adapter.
        assert (environment, revision) not in archive
        archive[environment, revision] = snapshot.read_bytes()

    def restore(*, environment, revision, destination):
        events.append("restore")
        assert destination.resolve() != source.resolve()
        assert not destination.exists() or not destination.samefile(source)
        if failure == "restore":
            raise OSError("Backup retrieval failed")
        destination.write_bytes(archive[environment, revision])
        assert records(destination) == before
        # These changes preserve row counts and pass SQLite integrity_check.
        changes = {
            "account": "UPDATE entry_accounts SET active=0",
            "ledger": """UPDATE cv_credit_history SET document='{"account_id":"client","quantity":99}'
                         WHERE event_id=1""",
            "pending-publication": "UPDATE cv_credit_publication_receipts SET event_id=2",
        }
        if failure in changes:
            with closing(sqlite3.connect(destination)) as db, db:
                db.execute(changes[failure])
            assert records(destination) != before

    def migrate():
        events.append("migration")
        assert records(source) == before

    prepare = getattr(railway_storage, "migrate_with_verified_backup", None)
    assert callable(prepare), "Missing isolated restore verification before SQLite migration"
    options = dict(source=source, environment=key[0], revision=key[1],
                   protect=protect, restore=restore, migrate=migrate)
    if failure is None:
        prepare(**options)
        assert events == ["backup", "restore", "migration"]
    else:
        with pytest.raises((OSError, ValueError, RuntimeError)):
            prepare(**options)
        assert events == (["backup"] if failure == "backup" else ["backup", "restore"])
    assert list(archive) == ([] if failure == "backup" else [key])
    assert records(source) == before
