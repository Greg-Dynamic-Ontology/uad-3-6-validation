"""IT-100R10S1. Compare independent builds using the artifacts written to disk."""
from hashlib import sha256
import json
from pathlib import Path

from openpyxl import Workbook

from app.services import gse_constraint_sources as sources


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def rebuild(tmp_path):
    root = tmp_path / "inputs"
    paths = []
    for agency in ("fannie-mae", "freddie-mac"):
        path = root / agency / "Appendix D-1 Sample" / "report.xml"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"<MESSAGE><AREA>5</AREA></MESSAGE>")
        paths.append(path)

    workbook = root / "rules.xlsx"
    book = Workbook()
    book.active.title = "Rules"
    book.active.append(["Unique ID", "Min Value", "Severity", "Message ID", " xPath"])
    book.active.append(["area-min", "1", "Fatal", "M1", "/MESSAGE/AREA"])
    book.save(workbook)
    book.close()
    paths.append(workbook)
    original = {path: digest(path) for path in paths}
    builds = []
    for location in ("first", "second"):
        output = tmp_path / location
        sources.generate_deployment_suite(
            root=root, output_dir=output, workbook_path=workbook,
            inventory=sources.inventory_agency_xml(
                root=root, versions={"fannie-mae": "v1", "freddie-mac": "v1"},
            ),
            approved_rules=[{
                "constraint_key": "area-min", "worksheet": "Rules", "spreadsheet_row": 2,
                "condition": "inclusive minimum", "minimum": "1", "step": "1",
                "severity": "Fatal", "message_id": "M1", "xpath": "/MESSAGE/AREA",
            }],
            generator_version="test-1",
            settings={"variants": ["exactly the minimum", "one permitted step below"]},
        )
        assert {path: digest(path) for path in paths} == original
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        builds.append((output, manifest["cases"]))
    return builds


def test_case_ids_and_ordered_manifests_match_across_output_locations(tmp_path):
    (_, first), (_, second) = rebuild(tmp_path)
    assert len(first) == 4
    assert all(case["case_id"] for case in first)
    assert len({case["case_id"] for case in first}) == 4
    assert first == second


def test_xml_digests_match_the_actual_files_in_each_build(tmp_path):
    fingerprints = []
    for output, cases in rebuild(tmp_path):
        assert len(cases) == 4
        hashes = []
        for case in cases:
            path = (output / Path(case["xml_path"])).resolve()
            assert path.is_relative_to(output.resolve())
            assert digest(path) == case["xml_digest"]
            hashes.append(case["xml_digest"])
        assert len(set(hashes)) == 2
        fingerprints.append(hashes)
    assert fingerprints[0] == fingerprints[1]


def test_reviewed_findings_are_reproducible_for_both_agencies(tmp_path):
    expected = {"constraint_key": "area-min", "message_id": "M1",
                "severity": "Fatal", "path": "/MESSAGE/AREA"}
    for _, cases in rebuild(tmp_path):
        assert len(cases) == 4
        assert len({case["source_id"] for case in cases}) == 2
        for source_id in {case["source_id"] for case in cases}:
            assert {case["variant"]: case["expected_findings"] for case in cases
                    if case["source_id"] == source_id} == {
                "exactly the minimum": [],
                "one permitted step below": [expected],
            }
