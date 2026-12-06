"""IT-77R1S2: Schema-invalid XML must not reach data validation."""

from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree as ET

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


def test_it_77_r1_s2_block_data_validation_when_schema_fails(monkeypatch):
    # Given a real appraisal document with the expected UAD context.
    assert SOURCE_XML.is_file(), (
        f"SETUP: required appraisal fixture is missing: {SOURCE_XML}"
    )
    original_bytes = SOURCE_XML.read_bytes()
    root = ET.fromstring(original_bytes)

    namespace = validation_module.NAMESPACE
    valuation_analysis = next(
        root.iter(f"{{{namespace}}}VALUATION_ANALYSIS"),
        None,
    )
    assert valuation_analysis is not None, (
        "SETUP: the appraisal fixture must contain VALUATION_ANALYSIS "
        "in the expected UAD namespace."
    )

    # Introduce a schema violation without breaking XML syntax or removing
    # the UAD context. The original fixture remains unchanged.
    invalid_element_name = "IT77R1S2_UNDECLARED_SCHEMA_ELEMENT"
    ET.SubElement(
        valuation_analysis,
        f"{{{namespace}}}{invalid_element_name}",
    ).text = "Deliberate schema violation"

    xml_text = ET.tostring(root, encoding="unicode")
    submitted_bytes = xml_text.encode("utf-8")
    package_name = "IT-77R1S2-schema-invalid.xml"

    reparsed = ET.fromstring(submitted_bytes)
    assert next(
        reparsed.iter(f"{{{namespace}}}VALUATION_ANALYSIS"),
        None,
    ) is not None

    # Establish the Given using the governed schema, without mocking it.
    expected_schema_report = validation_module.validate_uad36_xml_bytes(
        package_name=package_name,
        xml_bytes=submitted_bytes,
    )
    assert expected_schema_report.well_formed is True, (
        "SETUP: the submitted XML must remain well formed."
    )
    assert expected_schema_report.schema_valid is False, (
        "SETUP: the deliberate mutation must violate the governed schema."
    )
    assert expected_schema_report.findings, (
        "SETUP: the governed schema validator must explain the rejection."
    )

    # Observe the actual evaluator entry point. If called, it retains its
    # real behavior; no synthetic findings or success results are supplied.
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

    # Then the result records the schema failure and its actual findings.
    assessment = run.schema_assessment
    assert assessment is not None, (
        "IT-77R1S2: retain the governed schema assessment."
    )
    assert assessment.well_formed is True
    assert assessment.schema_valid is False, (
        "IT-77R1S2: record the governed schema rejection."
    )
    assert assessment.findings == expected_schema_report.findings, (
        "IT-77R1S2: preserve the actual schema failure findings."
    )

    # Empty data findings alone cannot prove that evaluation was blocked.
    assert evaluator_spy.call_count == 0, (
        "IT-77R1S2: no data-constraint evaluator may be invoked after "
        "schema failure; evaluate_required_data was called "
        f"{evaluator_spy.call_count} time(s)."
    )

    result = run.model_dump(mode="json")
    assert result.get("data_validation_stage") == "NOT_RUN_SCHEMA_GATE", (
        "IT-77R1S2: the serialized result must record "
        'data_validation_stage="NOT_RUN_SCHEMA_GATE"; got '
        f"{result.get('data_validation_stage')!r}."
    )
    assert run.passed is False, (
        "IT-77R1S2: a schema-invalid submission cannot pass validation."
    )

    # The retrievable run must preserve the same outcome.
    stored_run = service.get_run(run.run_id)
    assert stored_run is not None
    assert stored_run.model_dump(mode="json") == result

    assert SOURCE_XML.read_bytes() == original_bytes, (
        "IT-77R1S2: the original appraisal fixture must remain unchanged."
    )