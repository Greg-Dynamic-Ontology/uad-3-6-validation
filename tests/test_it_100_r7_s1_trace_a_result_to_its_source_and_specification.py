"""IT-100R7S1. Follow a QA execution back to its persisted case and rule."""
from hashlib import sha256

from rdflib import Literal, Namespace

from app.services import gse_constraint_sources as sources


QA = Namespace("https://dynamicontology.com/uad36/qa#")
XML = "<MESSAGE><AREA>private-report-marker</AREA></MESSAGE>"
SECRET = "synthetic-credential-marker"
DIGEST = sha256(XML.encode()).hexdigest()
PATH = "/MESSAGE/PROPERTY[2]/AREA"


def project(tmp_path):
    database = tmp_path / "qa.sqlite3"
    case = {
        "case_id": "case-1", "agency": "fannie-mae", "source_digest": DIGEST,
        "constraint_key": "area-minimum", "spreadsheet_row": 37,
        "xpath": "/MESSAGE/PROPERTY/AREA", "occurrence_key": "occ-2",
        "path": PATH, "variant": "one permitted step below", "derived_xml": XML,
    }
    finding = {"constraint_key": "area-minimum", "message_id": "M1",
               "severity": "Fatal", "path": PATH}
    execution = {
        "case_id": "case-1", "run_id": "run-7", "build": "candidate-4",
        "submission_id": "submission-9", "outcome": "FAIL",
        "expected_findings": [finding],
        "observed_findings": [dict(finding, message_id="M2", observed_value=XML)],
        "authorization": SECRET,
    }
    sources.record_qa_execution(database=database, case=case, execution=execution)
    assert database.read_bytes().startswith(b"SQLite format 3")
    case.clear()
    execution.clear()
    return sources.project_qa_evidence(database=database)


def test_follow_execution_to_the_original_case_and_specification(tmp_path):
    graph = project(tmp_path)
    execution, = graph.subjects(QA.submissionId, Literal("submission-9"))
    case, = graph.objects(execution, QA.testCase)
    for predicate, value in [
        (QA.caseId, "case-1"), (QA.agency, "fannie-mae"), (QA.sourceDigest, DIGEST),
        (QA.constraintKey, "area-minimum"), (QA.spreadsheetRow, 37),
        (QA.xpath, "/MESSAGE/PROPERTY/AREA"), (QA.occurrenceKey, "occ-2"),
        (QA.path, PATH), (QA.variant, "one permitted step below"),
    ]:
        assert set(graph.objects(case, predicate)) == {Literal(value)}


def test_distinguish_expected_and_observed_findings_on_the_execution(tmp_path):
    graph = project(tmp_path)
    execution, = graph.subjects(QA.submissionId, Literal("submission-9"))
    for predicate, value in [(QA.runId, "run-7"), (QA.build, "candidate-4"), (QA.outcome, "FAIL")]:
        assert set(graph.objects(execution, predicate)) == {Literal(value)}
    for predicate, message in [(QA.expectedFinding, "M1"), (QA.observedFinding, "M2")]:
        finding, = graph.objects(execution, predicate)
        assert set(graph.objects(finding, QA.messageId)) == {Literal(message)}
        assert (finding, QA.constraintKey, Literal("area-minimum")) in graph
        assert (finding, QA.severity, Literal("Fatal")) in graph
        assert (finding, QA.path, Literal(PATH)) in graph


def test_exclude_report_content_and_credentials_from_rdf(tmp_path):
    graph = project(tmp_path)
    assert len(graph) > 0
    turtle = graph.serialize(format="turtle")
    assert "private-report-marker" not in turtle
    assert SECRET not in turtle
