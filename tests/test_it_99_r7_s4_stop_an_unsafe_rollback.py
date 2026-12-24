"""Unsafe rollback must preserve migrated data and keep affected writes paused."""
from contextlib import closing
import json
import sqlite3
from unittest.mock import Mock

import pytest

from app.railway_routing import rollback_unhealthy_build


@pytest.mark.parametrize("target", ["production", "qa"])
def test_stop_an_unsafe_rollback(target, tmp_path):
    path = tmp_path / "migrated.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            PRAGMA user_version=2;
            CREATE TABLE payments (payment_id TEXT PRIMARY KEY, credits INTEGER NOT NULL);
            INSERT INTO payments VALUES ('committed-after-migration', 500);
        """)
    original = path.read_bytes()
    secret = "synthetic-private-credential"
    paused = set()
    records = []
    other = "qa" if target == "production" else "production"

    # The release adapter distinguishes stopping sales from pausing existing work.
    def suspend_writes(environment):
        assert environment == target
        paused.add("affected-writes")

    services = {
        target: dict(artifact="migrated-build", previous="schema-v1-build",
                     healthy=False, sqlite_path=path, credentials=secret,
                     suspend_writes=suspend_writes),
        other: dict(artifact="unchanged", sqlite_path=tmp_path / "other.sqlite3"),
    }

    def stop_sales(environment):
        assert environment == target
        paused.add("sales")

    def compatible(*, artifact, sqlite_path):
        assert "sales" in paused
        assert artifact == "schema-v1-build" and sqlite_path == path
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0] == 1

    deploy, recover, verify = Mock(), Mock(), Mock()
    with pytest.raises(ValueError) as error:
        rollback_unhealthy_build(
            actor="release-operator", authorized=True, target=target, services=services,
            stop_sales=stop_sales, compatible=compatible, deploy=deploy,
            recover=recover, verify=verify, audit=records.append,
        )

    deploy.assert_not_called()
    recover.assert_not_called()
    verify.assert_not_called()
    assert path.read_bytes() == original
    assert services[target]["artifact"] == "migrated-build"
    record, = records
    assert record["target"] == target and record["build"] == "schema-v1-build"
    assert record["verified"] is False and record["stage"] == "compatibility"
    assert secret not in json.dumps(records) + str(error.value)
    assert paused == {"sales", "affected-writes"}, "Affected writes must stay suspended pending approval"
    assert "schema" in record.get("reason", "").lower(), "Operator record must explain the schema failure"
