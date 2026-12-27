"""IT-100R3S3. Distinguish a repaired occurrence from a pre-existing failure."""
import pytest

from app.services import gse_constraint_sources as sources


ORIGINAL = b"<MESSAGE><AREA>-1</AREA><AREA>-2</AREA><ROOMS>0</ROOMS></MESSAGE>"
REPAIRED = ORIGINAL.replace(b"-1", b"100")
EDIT = {"path": "/MESSAGE/AREA[1]", "before": "-1", "after": "100"}
TARGET = {"finding_id": "area-minimum", "severity": "Fatal",
          "data_location": EDIT["path"], "count": 1}
OTHER = dict(TARGET, data_location="/MESSAGE/AREA[2]")
WARNING = {"finding_id": "rooms", "severity": "Warning",
           "data_location": "/MESSAGE/ROOMS", "count": 1}


def evidence(*findings):
    return {"build": "candidate", "status": "READY", "findings": [dict(f) for f in findings]}


@pytest.mark.parametrize("remaining, status", [
    pytest.param([WARNING, OTHER], "PASS", id="only-target-removed"),
    pytest.param([TARGET, WARNING], "FAIL", id="wrong-occurrence-removed"),
    pytest.param([OTHER], "FAIL", id="unrelated-warning-lost"),
    pytest.param([TARGET, OTHER, WARNING], "FAIL", id="violation-persists"),
    pytest.param([OTHER, WARNING, dict(TARGET, finding_id="unexpected")], "FAIL", id="new-finding"),
])
def test_repair_only_the_approved_occurrence(remaining, status):
    result = sources.compare_target_variant(
        original_xml=ORIGINAL, derived_xml=REPAIRED, approved_edits=[dict(EDIT)],
        baseline=evidence(TARGET, OTHER, WARNING), variant=evidence(*remaining),
        expected_additions=[], expected_removals=[dict(TARGET)],
    )
    assert result["status"] == status


def test_cannot_claim_removal_of_a_finding_absent_from_the_baseline():
    result = sources.compare_target_variant(
        original_xml=ORIGINAL, derived_xml=REPAIRED, approved_edits=[dict(EDIT)],
        baseline=evidence(OTHER, WARNING), variant=evidence(OTHER, WARNING),
        expected_additions=[], expected_removals=[dict(TARGET)],
    )
    assert result["status"] == "FAIL"


@pytest.mark.parametrize("value", ["-1", "-3"], ids=["unchanged-xml", "still-invalid"])
def test_existing_violation_is_not_a_newly_induced_failure(value):
    result = sources.compare_target_variant(
        original_xml=ORIGINAL, derived_xml=ORIGINAL.replace(b"-1", value.encode()),
        approved_edits=[] if value == "-1" else [dict(EDIT, after=value)],
        baseline=evidence(TARGET, OTHER, WARNING), variant=evidence(TARGET, OTHER, WARNING),
        expected_additions=[dict(TARGET)],
    )
    assert result["status"] == "FAIL"
