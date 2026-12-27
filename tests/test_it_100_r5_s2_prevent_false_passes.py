"""IT-100R5S2. Compare normalized target findings after baseline reconciliation."""
import pytest

from app.services import gse_constraint_sources as sources


TARGET = {
    "constraint_key": "area-minimum",
    "message_id": "M1",
    "severity": "Fatal",
    "path": "/MESSAGE/PROPERTY[2]/AREA",
}


def check(expected, actual, stage, rejected):
    report = {
        "rejected": rejected,
        "findings": [dict(f) for f in actual],
    }
    if stage is not None:
        report["data_validation_stage"] = stage
    return sources.assess_variant_outcome(
        expected_findings=[dict(f) for f in expected], report=report,
    )["status"]


@pytest.mark.parametrize("changes", [
    pytest.param({"constraint_key": "area-maximum"}, id="wrong-rule"),
    pytest.param({"message_id": "M2"}, id="wrong-message"),
    pytest.param({"severity": "Warning"}, id="wrong-severity"),
    pytest.param({"path": "/MESSAGE/PROPERTY[1]/AREA"}, id="wrong-occurrence"),
])
def test_rejection_for_a_different_finding_fails(changes):
    assert check([TARGET], [dict(TARGET, **changes)], "COMPLETED", True) == "FAIL"


def test_generic_parse_rejection_cannot_satisfy_a_negative_case():
    error = {"message": "Malformed XML"}
    assert check([TARGET], [error], "NOT_RUN_SCHEMA_GATE", True) == "FAIL"


def test_exact_target_finding_satisfies_a_negative_case():
    assert check([TARGET], [TARGET], "COMPLETED", True) == "PASS"


@pytest.mark.parametrize("stage", ["NOT_RUN_SCHEMA_GATE", "INCOMPLETE", None])
def test_no_findings_cannot_pass_without_completed_data_validation(stage):
    assert check([], [], stage, False) == "FAIL"


def test_completed_valid_case_without_target_finding_passes():
    assert check([], [], "COMPLETED", False) == "PASS"


def test_completed_valid_case_with_unexpected_target_finding_fails():
    assert check([], [TARGET], "COMPLETED", True) == "FAIL"
