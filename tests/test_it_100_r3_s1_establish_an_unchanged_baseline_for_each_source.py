"""IT-100R3S1. Capture baseline evidence before comparing derived reports."""
from unittest.mock import Mock

import pytest

from app.services import gse_constraint_sources as sources


@pytest.fixture
def original(tmp_path):
    path = tmp_path / "fannie-mae" / "Appendix D-1 Sample" / "report.xml"
    path.parent.mkdir(parents=True)
    content = b"<?xml version='1.0'?>\r\n<MESSAGE><AREA/><AREA/></MESSAGE>\r\n"
    path.write_bytes(content)
    source, = sources.inventory_agency_xml(root=tmp_path, versions={"fannie-mae": "v1"})
    return path, content, source


def test_record_original_findings_by_identifier_severity_and_path(tmp_path, original):
    path, content, source = original
    first = {"finding_id": "area", "severity": "Fatal", "data_location": "/MESSAGE/AREA[1]"}
    second = dict(first, data_location="/MESSAGE/AREA[2]")
    warning = dict(first, finding_id="review", severity="Warning")
    validate = Mock(return_value=[first, second, first.copy(), warning])

    sources.establish_baseline(root=tmp_path, source=source, build="candidate", validate=validate)

    validate.assert_called_once_with(content, build="candidate")
    assert path.read_bytes() == content
    baseline = source["baseline"]
    assert baseline["build"] == "candidate"
    assert baseline["status"] == "READY"
    assert sorted(
        (f["finding_id"], f["severity"], f["data_location"], f["count"])
        for f in baseline["findings"]
    ) == [
        ("area", "Fatal", "/MESSAGE/AREA[1]", 2),
        ("area", "Fatal", "/MESSAGE/AREA[2]", 1),
        ("review", "Warning", "/MESSAGE/AREA[1]", 1),
    ]


def test_completed_validation_without_findings_is_usable(tmp_path, original):
    _, _, source = original
    sources.establish_baseline(
        root=tmp_path, source=source, build="candidate", validate=Mock(return_value=[])
    )
    assert source["baseline"]["status"] == "READY"
    assert source["baseline"]["findings"] == []


@pytest.mark.parametrize("failure", ["missing-result", "timeout"])
def test_unavailable_evidence_blocks_comparison_even_with_an_old_baseline(tmp_path, original, failure):
    _, _, source = original
    source["baseline"] = {"status": "READY", "build": "previous", "findings": []}
    validate = Mock(return_value=None)
    if failure == "timeout":
        validate.side_effect = TimeoutError("Validation timed out")

    sources.establish_baseline(root=tmp_path, source=source, build="candidate", validate=validate)

    assert source["baseline"]["build"] == "candidate"
    assert source["baseline"]["status"] == "BLOCKED"
    assert source["baseline"]["reason"].strip()
