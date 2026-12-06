"""IT-77R1S4: Require a completed schema pass before data validation."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.models.validation import ValidationRequest
from app.services import validation as validation_module


ROOT = Path(__file__).resolve().parents[1]
SOURCE_XML = (
    ROOT
    / "tests"
    / "fixtures"
    / "it_46"
    / "r1"
    / "s1"
    / "SF1_Appraisal_v1.4.xml"
)


@pytest.mark.parametrize(
    "condition",
    [
        "unavailable-validator",
        "unavailable-governed-schema",
        "interrupted-assessment",
        "incomplete-assessment",
    ],
)
def test_it_77_r1_s4_block_data_validation_when_schema_assessment_cannot_complete(
    monkeypatch,
    condition,
):
    # Use valid XML so the operational failure cannot be confused with
    # a parsing failure or an actual schema rejection.
    assert SOURCE_XML.is_file(), (
        f"SETUP: required appraisal fixture is missing: {SOURCE_XML}"
    )
    original_bytes = SOURCE_XML.read_bytes()
    xml_text = original_bytes.decode("utf-8-sig")
    submitted_bytes = xml_text.encode("utf-8")
    package_name = f"IT-77R1S4-{condition}.xml"

    real_schema_report = validation_module.validate_uad36_xml_bytes(
        package_name=package_name,
        xml_bytes=submitted_bytes,
    )
    assert real_schema_report.well_formed is True, (
        "SETUP: this scenario requires well-formed XML."
    )
    assert real_schema_report.schema_valid is True, (
        "SETUP: the XML must pass the governed schema before introducing "
        "the operational condition."
    )

    # Simulate the condition at the schema-assessment boundary.
    # Exceptions represent operational failures, not invalid XML.
    errors = {
        "unavailable-validator": RuntimeError(
            "IT-77R1S4: schema validator is unavailable."
        ),
        "unavailable-governed-schema": FileNotFoundError(
            "IT-77R1S4: governed schema is unavailable."
        ),
        "interrupted-assessment": InterruptedError(
            "IT-77R1S4: schema assessment was interrupted."
        ),
    }

    if condition == "incomplete-assessment":
        # No conclusive schema outcome exists. False would instead mean
        # a completed rejection, so it must not stand in for incompleteness.
        incomplete_report = SimpleNamespace(
            schema_name=real_schema_report.schema_name,
            well_formed=True,
            schema_valid=None,
            findings=[],
        )
        schema_spy = Mock(return_value=incomplete_report)
    else:
        schema_spy = Mock(side_effect=errors[condition])

    monkeypatch.setattr(
        validation_module,
        "validate_uad36_xml_bytes",
        schema_spy,
    )

    # Observe the actual data evaluator. Do not manufacture an empty
    # finding list as a substitute for proving that it was never called.
    evaluator_spy = Mock(
        wraps=validation_module.evaluate_required_data,
    )
    monkeypatch.setattr(
        validation_module,
        "evaluate_required_data",
        evaluator_spy,
    )

    service = validation_module.ValidationService()

    # When UAD validates the submission.
    run = service.validate(
        ValidationRequest(
            package_name=package_name,
            xml_text=xml_text,
        )
    )

    schema_spy.assert_called_once_with(
        package_name=package_name,
        xml_bytes=submitted_bytes,
    )

    # Then the result identifies an operational/incomplete outcome.
    assert run.processing_status == "incomplete", (
        f"IT-77R1S4 [{condition}]: schema assessment could not complete; "
        "record an incomplete processing outcome rather than a completed "
        f"schema rejection; got {run.processing_status!r}."
    )
    assert run.failure is not None, (
        f"IT-77R1S4 [{condition}]: record the operational failure."
    )
    assert run.failure.message.strip(), (
        f"IT-77R1S4 [{condition}]: provide a failure explanation."
    )
    assert run.failure.suggested_action.strip(), (
        f"IT-77R1S4 [{condition}]: provide a recovery action."
    )

    # A conclusive assessment must not be fabricated from an unavailable,
    # interrupted, or incomplete assessment. In particular, neither True
    # (pass) nor False (completed rejection) is an honest schema outcome.
    assessment = run.schema_assessment
    if assessment is not None:
        assert assessment.schema_valid is None, (
            f"IT-77R1S4 [{condition}]: an incomplete assessment must not "
            "be represented as a conclusive schema pass or rejection; "
            f"got schema_valid={assessment.schema_valid!r}."
        )

    assert evaluator_spy.call_count == 0, (
        f"IT-77R1S4 [{condition}]: no data-constraint evaluator may be "
        "invoked without a completed schema pass; "
        f"evaluate_required_data was called {evaluator_spy.call_count} time(s)."
    )

    result = run.model_dump(mode="json")
    assert result.get("data_validation_stage") == "NOT_RUN_SCHEMA_GATE", (
        f"IT-77R1S4 [{condition}]: record "
        'data_validation_stage="NOT_RUN_SCHEMA_GATE"; got '
        f"{result.get('data_validation_stage')!r}."
    )
    assert run.passed is False, (
        f"IT-77R1S4 [{condition}]: an incomplete schema assessment "
        "cannot produce a passing validation result."
    )

    # Coverage must agree with the fact that no data evaluation occurred.
    assert run.coverage is not None, (
        f"IT-77R1S4 [{condition}]: retain the selected-rule coverage record."
    )
    assert run.coverage.selected_rule_ids, (
        "SETUP: this scenario requires selected data constraints."
    )
    assert run.coverage.evaluated_rule_ids == [], (
        f"IT-77R1S4 [{condition}]: do not claim evaluated data constraints."
    )
    assert run.coverage.complete is False
    assert sorted(
        item.rule_id for item in run.coverage.not_evaluated
    ) == sorted(run.coverage.selected_rule_ids), (
        f"IT-77R1S4 [{condition}]: account for every selected constraint "
        "as not evaluated."
    )
    assert all(
        item.reason.strip() for item in run.coverage.not_evaluated
    ), (
        f"IT-77R1S4 [{condition}]: explain why evaluation was blocked."
    )

    # Retrieval must preserve the recorded operational outcome.
    stored_run = service.get_run(run.run_id)
    assert stored_run is not None
    assert stored_run.model_dump(mode="json") == result

    assert SOURCE_XML.read_bytes() == original_bytes, (
        "IT-77R1S4: the original appraisal fixture must remain unchanged."
    )