"""IT-100R3S2. Isolate the approved XML edit and its expected finding delta."""
import pytest

from app.services import gse_constraint_sources as sources


ORIGINAL = b"<MESSAGE><AREA>100</AREA><ROOMS>0</ROOMS></MESSAGE>"
DERIVED = ORIGINAL.replace(b"100", b"-1")
EDIT = {"path": "/MESSAGE/AREA", "before": "100", "after": "-1"}
UNRELATED = {"finding_id": "rooms", "severity": "Warning",
             "data_location": "/MESSAGE/ROOMS", "count": 1}
TARGET = {"finding_id": "area-minimum", "severity": "Fatal",
          "data_location": "/MESSAGE/AREA", "count": 1}


def compare(xml, findings):
    def evidence(rows):
        return {"build": "candidate", "status": "READY", "findings": [dict(r) for r in rows]}

    return sources.compare_target_variant(
        original_xml=ORIGINAL,
        derived_xml=xml,
        approved_edits=[dict(EDIT)],
        baseline=evidence([UNRELATED]),
        variant=evidence(findings),
        expected_additions=[dict(TARGET)],
    )


def test_record_only_the_target_edit_and_preserve_unrelated_finding():
    result = compare(DERIVED, [TARGET, UNRELATED])
    assert result["status"] == "PASS"
    assert result["xml_diff"] == [EDIT]


@pytest.mark.parametrize("xml", [
    pytest.param(ORIGINAL, id="missing-target-edit"),
    pytest.param(DERIVED.replace(b"-1", b"-2"), id="unapproved-target-value"),
    pytest.param(DERIVED.replace(b"<ROOMS>0", b"<ROOMS>2"), id="extra-unrelated-edit"),
    pytest.param(DERIVED.replace(b"<ROOMS>", b'<ROOMS unit="extra">'), id="extra-attribute"),
])
def test_reject_unapproved_xml_even_when_findings_match(xml):
    assert compare(xml, [UNRELATED, TARGET])["status"] == "FAIL"


@pytest.mark.parametrize("findings", [
    pytest.param([TARGET], id="lost-unrelated-finding"),
    pytest.param([UNRELATED], id="missing-target-finding"),
    pytest.param([UNRELATED, TARGET, dict(TARGET, finding_id="unexpected")], id="new-finding"),
    pytest.param([dict(UNRELATED, severity="Fatal"), TARGET], id="changed-severity"),
    pytest.param([UNRELATED, dict(TARGET, data_location="/MESSAGE/ROOMS")], id="wrong-path"),
    pytest.param([UNRELATED, dict(TARGET, count=2)], id="extra-occurrence"),
])
def test_reject_unexpected_finding_changes_even_when_xml_matches(findings):
    assert compare(DERIVED, findings)["status"] == "FAIL"
