"""IT-100R7S2. Recover QA publication from SQLite without another XML submission."""
from contextlib import closing
from hashlib import sha256
import sqlite3
from unittest.mock import Mock

import pytest
from rdflib import Graph, Literal, RDF

from app.services import gse_constraint_sources as sources


def record(database, submission):
    case = {
        "case_id": "case-1", "agency": "fannie-mae", "source_digest": sha256(b"sample").hexdigest(),
        "constraint_key": "area-minimum", "spreadsheet_row": 37, "xpath": "/MESSAGE/AREA",
        "occurrence_key": "occ-1", "path": "/MESSAGE/AREA", "variant": "exactly the minimum",
    }
    execution = {
        "case_id": "case-1", "run_id": "run-1", "build": "candidate",
        "submission_id": submission, "outcome": "PASS",
        "expected_findings": [], "observed_findings": [],
    }
    sources.record_qa_execution(database=database, case=case, execution=execution)


def test_pending_publication_and_result_commit_together(tmp_path):
    database = tmp_path / "qa.sqlite3"
    record(database, "first")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT run_id, submission_id FROM qa_publication_outbox").fetchall() == [
            ("run-1", "first")
        ]
        db.execute("""
            CREATE TRIGGER fail_enqueue BEFORE INSERT ON qa_publication_outbox
            BEGIN SELECT RAISE(ABORT, 'enqueue failed'); END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="enqueue failed"):
        record(database, "second")
    with closing(sqlite3.connect(database)) as db:
        for table in ("qa_executions", "qa_publication_outbox"):
            assert db.execute(f"SELECT submission_id FROM {table}").fetchall() == [("first",)]


@pytest.mark.parametrize("accepted", [False, True], ids=["offline", "lost-acknowledgement"])
def test_retry_only_rdf_and_keep_one_logical_execution(tmp_path, accepted):
    database = tmp_path / "qa.sqlite3"
    record(database, "submission-1")
    remote = Graph()

    def unavailable(graph):
        if accepted:
            remote.addN((s, p, o, remote) for s, p, o in graph)
        raise ConnectionError("QA GraphDB unavailable")

    failed = Mock(side_effect=unavailable)
    sources.sync_qa_evidence(database=database, publish=failed)
    failed.assert_called_once()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT submission_id FROM qa_executions").fetchall() == [("submission-1",)]
        assert db.execute("SELECT submission_id FROM qa_publication_outbox").fetchall() == [("submission-1",)]
    assert len(set(remote.subjects(RDF.type, sources.QA.Execution))) == int(accepted)

    # A fresh worker has only the database and an RDF publisher. No XML is available.
    recovered = Mock(side_effect=lambda graph: remote.addN((s, p, o, remote) for s, p, o in graph))
    sources.sync_qa_evidence(database=database, publish=recovered)
    sources.sync_qa_evidence(database=database, publish=recovered)
    recovered.assert_called_once()
    execution, = remote.subjects(RDF.type, sources.QA.Execution)
    assert (execution, sources.QA.submissionId, Literal("submission-1")) in remote
    assert (execution, sources.QA.outcome, Literal("PASS")) in remote
    assert set(remote) == set(sources.project_qa_evidence(database=database))
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT count(*) FROM qa_publication_outbox").fetchone() == (0,)
