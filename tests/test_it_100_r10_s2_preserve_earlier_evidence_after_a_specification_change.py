"""IT-100R10S2. Track revisions without rewriting or reusing prior evidence."""
import json

import pytest
from openpyxl import Workbook

from app.services import gse_constraint_sources as sources


def generate(root, output, minimum, previous=None):
    workbook = root / "rules.xlsx"
    book = Workbook()
    book.active.title = "Rules"
    book.active.append(["Unique ID", "Min Value", " xPath"])
    rules = []
    for row, (key, limit) in enumerate([("area", minimum), ("height", "3")], 2):
        path = "/MESSAGE/" + key.upper()
        book.active.append([key, limit, path])
        rules.append({"constraint_key": key, "worksheet": "Rules", "spreadsheet_row": row,
                      "condition": "inclusive minimum", "minimum": limit, "step": "1",
                      "severity": "Fatal", "message_id": key, "xpath": path})
    if previous is None or minimum != "1":
        book.save(workbook)
    book.close()
    inventory = sources.inventory_agency_xml(
        root=root, versions={"fannie-mae": "v1", "freddie-mac": "v1"},
    )
    sources.generate_deployment_suite(
        root=root, output_dir=output, workbook_path=workbook,
        inventory=inventory, approved_rules=rules, generator_version="test-1",
        settings={"variants": ["exactly the minimum"]},
        **({"previous_manifest": previous} if previous is not None else {}),
    )
    return json.loads((output / "manifest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("change", ["constraint", "xml"])
def test_preserve_previous_revision_and_identify_only_affected_cases(tmp_path, change):
    root = tmp_path / "inputs"
    for agency in ("fannie-mae", "freddie-mac"):
        path = root / agency / "Appendix D-1 Sample" / "report.xml"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"<MESSAGE><AREA>5</AREA><HEIGHT>6</HEIGHT></MESSAGE>")

    prior = tmp_path / "prior"
    old = generate(root, prior, "1")
    database = tmp_path / "results.sqlite3"
    executions = []
    for case in old["cases"]:
        result = {"case_id": case["case_id"], "run_id": "first-run", "build": "candidate",
                  "submission_id": "submission-" + case["case_id"], "outcome": "PASS",
                  "specification_digest": old["revision"], "expected_findings": [],
                  "observed_findings": []}
        sources.record_qa_execution(database=database, case=case, execution=result)
        executions.append(result)
    evidence = set(sources.project_qa_evidence(database=database))
    assert evidence
    files = {p.name: p.read_bytes() for p in prior.iterdir()}
    assert len(files) == 5

    if change == "xml":
        sample = root / "fannie-mae" / "Appendix D-1 Sample" / "report.xml"
        sample.write_bytes(b"<MESSAGE><AREA>8</AREA><HEIGHT>9</HEIGHT></MESSAGE>")
    new = generate(root, tmp_path / "revised", "2" if change == "constraint" else "1", old)

    assert new["revision"] != old["revision"]
    assert new["previous_revision"] == old["revision"]
    assert len(new["cases"]) == 4
    affected = [c for c in new["cases"] if
                (c["constraint_key"] == "area" if change == "constraint" else c["agency"] == "fannie-mae")]
    assert len(affected) == 2
    assert set(new["affected_case_ids"]) == {c["case_id"] for c in affected}
    assert new["changed_rule_keys"] == (["area"] if change == "constraint" else [])
    assert set(new["changed_source_ids"]) == ({c["source_id"] for c in affected} if change == "xml" else set())
    assert {p.name: p.read_bytes() for p in prior.iterdir()} == files
    assert set(sources.project_qa_evidence(database=database)) == evidence

    decision = sources.evaluate_coverage_gate(
        constraint_keys=["area", "height"], source_ids={c["source_id"] for c in new["cases"]},
        matrix=new["matrix"], cases=new["cases"], executions=executions, exclusions=[],
        build="candidate", specification_digest=new["revision"],
    )
    assert decision["status"] == "BLOCKED"
    assert decision["passed_count"] == 0
