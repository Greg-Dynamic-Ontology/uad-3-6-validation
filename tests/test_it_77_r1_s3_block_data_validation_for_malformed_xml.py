"""IT-77R1S3: Malformed XML must not reach data validation."""

from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest

from app.models.validation import ValidationRequest
from app.services import validation as validation_module


def test_it_77_r1_s3_block_data_validation_for_malformed_xml(monkeypatch):
    # Given XML with the expected namespace and UAD context, but mismatched
    # closing tags that make the document unambiguously malformed.
    namespace = validation_module.NAMESPACE
    xml_text = (
        f'<MESSAGE xmlns="{namespace}">'
        "<VALUATION_ANALYSIS>"
        "</MESSAGE>"
    )
    package_name = "IT-77R1S3-malformed.xml"

    with pytest.raises(ET.ParseError):
        ET.fromstring(xml_text)

    # Establish the parsing failure through the real governed validator.
    expected_schema_report = validation_module.validate_uad36_xml_bytes(
        package_name=package_name,
        xml_bytes=xml_text.encode("utf-8"),
    )
    assert expected_schema_report.well_formed is False, (
        "SETUP: the governed validator must recognize malformed XML."
    )
    assert expected_schema_report.schema_valid is False, (
        "SETUP: malformed XML cannot pass the governed schema."
    )
    assert expected_schema_report.findings, (
        "SETUP: the governed validator must report the parsing failure."
    )

    # Observe the actual evaluator entry point without replacing its behavior.
    evaluator_spy = Mock(
        wraps=validation_module.evaluate_required_data,
    )
    monkeypatch.setattr(
        validation_module,
        "evaluate_required_data",
        evaluator_spy,
    )

    service = validation_module.ValidationService()

    # When UAD validates the malformed submission.
    run = service.validate(
        ValidationRequest(
            package_name=package_name,
            xml_text=xml_text,
        )
    )

    # Then the parsing failure is recorded, with no schema pass.
    assessment = run.schema_assessment
    assert assessment is not None, (
        "IT-77R1S3: retain the assessment identifying the parsing failure."
    )
    assert assessment.well_formed is False, (
        "IT-77R1S3: record that the submitted XML is not well formed."
    )
    assert assessment.schema_valid is False, (
        "IT-77R1S3: no schema pass may be recorded for malformed XML."
    )
    assert assessment.findings == expected_schema_report.findings, (
        "IT-77R1S3: preserve the actual parsing-failure findings."
    )

    assert run.failure is not None, (
        "IT-77R1S3: record a customer-facing explanation of the failure."
    )
    assert "pars" in run.failure.message.lower(), (
        "IT-77R1S3: identify the failure as a parsing failure; got "
        f"{run.failure.message!r}."
    )

    # An empty finding list alone would not prove evaluation was blocked.
    assert evaluator_spy.call_count == 0, (
        "IT-77R1S3: no data-constraint evaluator may be invoked for "
        "malformed XML; evaluate_required_data was called "
        f"{evaluator_spy.call_count} time(s)."
    )

    result = run.model_dump(mode="json")
    assert result.get("data_validation_stage") == "NOT_RUN_SCHEMA_GATE", (
        "IT-77R1S3: the serialized result must record "
        'data_validation_stage="NOT_RUN_SCHEMA_GATE"; got '
        f"{result.get('data_validation_stage')!r}."
    )
    assert run.passed is False, (
        "IT-77R1S3: malformed XML cannot produce a passing result."
    )

    # Retrieving the run must preserve the recorded failure and stage status.
    stored_run = service.get_run(run.run_id)
    assert stored_run is not None
    assert stored_run.model_dump(mode="json") == result