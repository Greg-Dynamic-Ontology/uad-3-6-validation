"""IT-100R6S2. Missing evidence cannot establish non-applicability."""
import pytest

from app.services import gse_constraint_sources as sources


PARENT = "/MESSAGE/PROPERTY"
CONDITION = PARENT + "/GARAGE/ATTACHED"
TARGET = PARENT + "/GARAGE/AREA"


def plan(original, fragment, review=None):
    spec = {
        "constraint_key": "garage-area",
        "condition": "conditional requirement",
        "condition_path": CONDITION,
        "true_value": "Y",
        "present_value": "200",
        "message_id": "M1",
        "severity": "Fatal",
    }
    if review is not None:
        spec["reviewed_non_applicability"] = review
    return sources.plan_synthetic_pair(
        original_xml=original, specification=spec, parent_path=PARENT,
        prerequisite_xml=fragment, target_path=TARGET,
    )


def assert_no_generated_cases(result):
    assert result["cases"] == []
    assert result["synthetic_case_count"] == 0
    assert result["original_occurrence_count"] == 0


@pytest.mark.parametrize("original, fragment, missing", [
    pytest.param(b"<MESSAGE/>", b"<GARAGE><ATTACHED>Y</ATTACHED></GARAGE>",
                 PARENT, id="missing-source-parent"),
    pytest.param(b"<MESSAGE><PROPERTY/></MESSAGE>", b"<GARAGE/>",
                 CONDITION, id="missing-condition"),
    pytest.param(b"<MESSAGE><PROPERTY/></MESSAGE>", b"<GARAGE><ATTACHED>N</ATTACHED></GARAGE>",
                 CONDITION, id="synthetic-condition-not-established"),
])
def test_unproven_context_is_blocked_with_the_missing_prerequisite(original, fragment, missing):
    result = plan(original, fragment)
    assert result["status"] == "BLOCKED"
    assert missing in result["reason"]
    assert_no_generated_cases(result)


def test_reviewed_irrelevance_preserves_the_reason_without_inventing_a_garage():
    original = b"<MESSAGE><PROPERTY><HAS_GARAGE>N</HAS_GARAGE></PROPERTY></MESSAGE>"
    reason = "Reviewed source explicitly states this property has no garage."
    result = plan(original, None, review=reason)
    assert result["status"] == "NOT APPLICABLE"
    assert result["reason"] == reason
    assert_no_generated_cases(result)
