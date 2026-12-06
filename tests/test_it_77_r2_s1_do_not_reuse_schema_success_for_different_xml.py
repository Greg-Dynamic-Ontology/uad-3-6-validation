"""IT-77R2S1: Schema success belongs to the exact submitted content."""

from hashlib import sha256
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


def test_it_77_r2_s1_do_not_reuse_schema_success_for_different_xml(
    monkeypatch,
    required_data_baseline_clock,
):
    assert SOURCE_XML.is_file(), (
        f"SETUP: required appraisal fixture is missing: {SOURCE_XML}"
    )
    fixture_bytes = SOURCE_XML.read_bytes()
    original_text = fixture_bytes.decode("utf-8-sig")
    original_bytes = original_text.encode("utf-8")
    package_name = "IT-77R2S1-report.xml"

    real_schema_validator = validation_module.validate_uad36_xml_bytes

    # Establish that the original content passes the real governed schema.
    original_report = real_schema_validator(
        package_name=package_name,
        xml_bytes=original_bytes,
    )
    assert original_report.well_formed is True
    assert original_report.schema_valid is True, (
        "SETUP: the original report must pass the governed schema."
    )

    # Modify the XML without breaking its syntax or removing its UAD context.
    root = ET.fromstring(original_bytes)
    valuation_analysis = next(
        root.iter(
            f"{{{validation_module.NAMESPACE}}}VALUATION_ANALYSIS"
        ),
        None,
    )
    assert valuation_analysis is not None, (
        "SETUP: the original report must contain the expected UAD context."
    )
    ET.SubElement(
        valuation_analysis,
        (
            f"{{{validation_module.NAMESPACE}}}"
            "IT77R2S1_UNDECLARED_SCHEMA_ELEMENT"
        ),
    ).text = "Deliberate schema violation"

    modified_text = ET.tostring(root, encoding="unicode")
    modified_bytes = modified_text.encode("utf-8")
    assert modified_bytes != original_bytes

    modified_report = real_schema_validator(
        package_name=package_name,
        xml_bytes=modified_bytes,
    )
    assert modified_report.well_formed is True, (
        "SETUP: the modified report must remain well formed."
    )
    assert modified_report.schema_valid is False, (
        "SETUP: the modified report must violate the governed schema."
    )
    assert modified_report.findings

    expected_schema_hash = sha256(
        validation_module.UAD36_SCHEMA_PATH.read_bytes()
    ).hexdigest()

    # Observe real assessment and evaluation, without substituting outcomes.
    schema_spy = Mock(wraps=real_schema_validator)
    evaluator_spy = Mock(
        wraps=validation_module.evaluate_required_data,
    )
    monkeypatch.setattr(
        validation_module,
        "validate_uad36_xml_bytes",
        schema_spy,
    )
    monkeypatch.setattr(
        validation_module,
        "evaluate_required_data",
        evaluator_spy,
    )

    service = validation_module.ValidationService()

    # Given an original submission with a recorded schema pass.
    original_run = service.validate(
        ValidationRequest(
            package_name=package_name,
            xml_text=original_text,
        )
    )
    schema_spy.assert_called_once_with(
        package_name=package_name,
        xml_bytes=original_bytes,
    )
    assert original_run.schema_assessment is not None
    assert original_run.schema_assessment.schema_valid is True
    assert original_run.source_sha256 == sha256(original_bytes).hexdigest()
    assert evaluator_spy.call_count == 1, (
        "IT-77R2S1: the original schema-valid submission must reach "
        "data evaluation."
    )
    original_result = original_run.model_dump(mode="json")

    # Reset only call history. Preserve the service and its recorded run.
    schema_spy.reset_mock()
    evaluator_spy.reset_mock()

    # When changed content is submitted under the same filename.
    modified_run = service.validate(
        ValidationRequest(
            package_name=package_name,
            xml_text=modified_text,
        )
    )

    # Then assessment applies to the modified bytes.
    schema_spy.assert_called_once_with(
        package_name=package_name,
        xml_bytes=modified_bytes,
    )
    assessment = modified_run.schema_assessment
    assert assessment is not None
    assert assessment.well_formed is True
    assert assessment.schema_valid is False, (
        "IT-77R2S1: the original schema pass must not be reused for "
        "modified schema-invalid content."
    )
    assert assessment.findings == modified_report.findings, (
        "IT-77R2S1: retain the schema findings for the modified content."
    )

    assert evaluator_spy.call_count == 0, (
        "IT-77R2S1: the original report's schema pass must not authorize "
        "data evaluation of the modified report; evaluator calls: "
        f"{evaluator_spy.call_count}."
    )
    assert modified_run.data_validation_stage == "NOT_RUN_SCHEMA_GATE"
    assert modified_run.passed is False

    # Identify the exact submitted content and the governed schema used.
    assert modified_run.package_name == package_name
    assert modified_run.source_sha256 == sha256(modified_bytes).hexdigest(), (
        "IT-77R2S1: record the modified submission's content hash."
    )
    assert modified_run.source_sha256 != original_run.source_sha256
    assert assessment.schema_name == modified_report.schema_name
    assert assessment.schema_version == validation_module.UAD36_SCHEMA_VERSION
    assert assessment.sha256 == expected_schema_hash, (
        "IT-77R2S1: identify the governed schema used for this assessment."
    )

    # Both submissions remain independently retrievable.
    assert modified_run.run_id != original_run.run_id

    stored_modified = service.get_run(modified_run.run_id)
    assert stored_modified is not None
    assert stored_modified.model_dump(mode="json") == (
        modified_run.model_dump(mode="json")
    )

    stored_original = service.get_run(original_run.run_id)
    assert stored_original is not None
    assert stored_original.model_dump(mode="json") == original_result, (
        "IT-77R2S1: processing the modified report must not overwrite "
        "the original report's recorded outcome."
    )
    assert SOURCE_XML.read_bytes() == fixture_bytes