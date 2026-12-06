"""IT-77R3S2: Corrected content gets its own schema and data assessment."""

from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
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
    / "0100.0007-UAD1001-missing-AddressLineText.xml"
)


def test_it_77_r3_s2_evaluate_data_after_corrected_report_passes_schema(
    monkeypatch,
    required_data_baseline_clock,
):
    # The corrected report is schema-valid but deliberately retains a
    # real data error. Schema success must not conceal that data finding.
    assert SOURCE_XML.is_file(), (
        f"SETUP: required appraisal fixture is missing: {SOURCE_XML}"
    )
    original_fixture_bytes = SOURCE_XML.read_bytes()
    corrected_text = original_fixture_bytes.decode("utf-8-sig")
    corrected_bytes = corrected_text.encode("utf-8")
    corrected_hash = sha256(corrected_bytes).hexdigest()
    package_name = "IT-77R3S2-report.xml"

    real_schema_validator = validation_module.validate_uad36_xml_bytes
    real_data_evaluator = validation_module.evaluate_required_data

    corrected_schema_report = real_schema_validator(
        package_name=package_name,
        xml_bytes=corrected_bytes,
    )
    assert corrected_schema_report.well_formed is True
    assert corrected_schema_report.schema_valid is True, (
        "SETUP: the corrected report must pass the governed schema."
    )

    # Construct the earlier submission by adding an invalid element.
    earlier_root = ET.fromstring(corrected_bytes)
    valuation_analysis = next(
        earlier_root.iter(
            f"{{{validation_module.NAMESPACE}}}VALUATION_ANALYSIS"
        ),
        None,
    )
    assert valuation_analysis is not None, (
        "SETUP: the fixture must contain the expected UAD context."
    )
    ET.SubElement(
        valuation_analysis,
        (
            f"{{{validation_module.NAMESPACE}}}"
            "IT77R3S2_UNDECLARED_SCHEMA_ELEMENT"
        ),
    ).text = "Schema error removed by the correction"

    earlier_text = ET.tostring(earlier_root, encoding="unicode")
    earlier_bytes = earlier_text.encode("utf-8")
    earlier_hash = sha256(earlier_bytes).hexdigest()
    assert earlier_hash != corrected_hash

    earlier_schema_report = real_schema_validator(
        package_name=package_name,
        xml_bytes=earlier_bytes,
    )
    assert earlier_schema_report.well_formed is True
    assert earlier_schema_report.schema_valid is False, (
        "SETUP: the earlier submission must fail the governed schema."
    )
    assert earlier_schema_report.findings

    expected_corrected_tree = ET.tostring(
        ET.fromstring(corrected_bytes),
        encoding="utf-8",
    )
    events = []
    evaluated_findings = []
    evaluated_outcomes = []
    evaluator_scopes = []

    def observe_schema(*, package_name, xml_bytes):
        digest = sha256(xml_bytes).hexdigest()
        events.append(("schema-start", digest))
        report = real_schema_validator(
            package_name=package_name,
            xml_bytes=xml_bytes,
        )
        events.append(
            (
                "schema-pass" if report.schema_valid else "schema-fail",
                digest,
            )
        )
        return report

    def observe_data(root, investor_scope, *, evaluation_coverage):
        # The corrected report must earn its own schema pass before
        # the evaluator starts. The earlier rejection grants no permission.
        assert events == [
            ("schema-start", earlier_hash),
            ("schema-fail", earlier_hash),
            ("schema-start", corrected_hash),
            ("schema-pass", corrected_hash),
        ], (
            "IT-77R3S2: data evaluation must begin only after schema "
            "success for the corrected content."
        )
        assert ET.tostring(root, encoding="utf-8") == expected_corrected_tree, (
            "IT-77R3S2: evaluate the corrected report's XML tree."
        )

        events.append(("data-start", corrected_hash))
        evaluator_scopes.append(investor_scope)

        findings = list(
            real_data_evaluator(
                root,
                investor_scope,
                evaluation_coverage=evaluation_coverage,
            )
        )
        evaluated_findings.extend(
            finding.model_dump(mode="json") for finding in findings
        )
        evaluated_outcomes.extend(deepcopy(evaluation_coverage))
        events.append(("data-finish", corrected_hash))
        return findings

    monkeypatch.setattr(
        validation_module,
        "validate_uad36_xml_bytes",
        observe_schema,
    )
    monkeypatch.setattr(
        validation_module,
        "evaluate_required_data",
        observe_data,
    )

    service = validation_module.ValidationService()

    # Given an earlier submission rejected by the schema gate.
    earlier_run = service.validate(
        ValidationRequest(
            package_name=package_name,
            xml_text=earlier_text,
        )
    )
    assert events == [
        ("schema-start", earlier_hash),
        ("schema-fail", earlier_hash),
    ]
    assert earlier_run.schema_assessment is not None
    assert earlier_run.schema_assessment.schema_valid is False
    assert earlier_run.schema_assessment.findings == (
        earlier_schema_report.findings
    )
    assert earlier_run.data_validation_stage == "NOT_RUN_SCHEMA_GATE"
    assert earlier_run.passed is False
    assert earlier_run.failure is not None
    assert earlier_run.findings == []
    assert earlier_run.coverage is not None
    assert earlier_run.coverage.selected_rule_ids
    assert earlier_run.coverage.evaluated_rule_ids == []
    assert earlier_run.coverage.complete is False
    assert Counter(
        item.rule_id for item in earlier_run.coverage.not_evaluated
    ) == Counter(earlier_run.coverage.selected_rule_ids)

    earlier_snapshot = deepcopy(earlier_run.model_dump(mode="json"))

    # When the corrected content is submitted through the same service.
    corrected_request = ValidationRequest(
        package_name=package_name,
        xml_text=corrected_text,
    )
    corrected_run = service.validate(corrected_request)

    assert events == [
        ("schema-start", earlier_hash),
        ("schema-fail", earlier_hash),
        ("schema-start", corrected_hash),
        ("schema-pass", corrected_hash),
        ("data-start", corrected_hash),
        ("data-finish", corrected_hash),
    ], (
        "IT-77R3S2: the correction must receive a fresh schema assessment "
        "followed by actual data evaluation."
    )
    assert evaluator_scopes == [corrected_request.investor_scope]

    # The correction records independent identity and stage outcomes.
    assert corrected_run.run_id != earlier_run.run_id
    assert corrected_run.package_name == package_name
    assert corrected_run.source_sha256 == corrected_hash
    assert earlier_run.source_sha256 == earlier_hash

    assessment = corrected_run.schema_assessment
    assert assessment is not None
    assert assessment.well_formed is True
    assert assessment.schema_valid is True
    assert assessment.findings == corrected_schema_report.findings
    assert assessment.schema_version == validation_module.UAD36_SCHEMA_VERSION
    assert assessment.sha256 == sha256(
        validation_module.UAD36_SCHEMA_PATH.read_bytes()
    ).hexdigest()

    # Retain the real evaluator's findings, not findings from the earlier run.
    assert evaluated_findings, (
        "SETUP: the corrected fixture must retain a real data error."
    )
    assert any(
        finding.get("rule_id") == "UAD1001"
        and finding.get("row_id") == "0100.0007"
        for finding in evaluated_findings
    ), (
        "SETUP: the corrected fixture must expose its missing-address "
        "data finding after passing schema validation."
    )
    assert [
        finding.model_dump(mode="json")
        for finding in corrected_run.findings
    ] == evaluated_findings, (
        "IT-77R3S2: retain the actual findings for the corrected submission."
    )
    assert corrected_run.passed is False, (
        "IT-77R3S2: correcting the schema does not erase a remaining "
        "blocking data error."
    )

    coverage = corrected_run.coverage
    assert coverage is not None
    assert evaluated_outcomes
    assert all(
        item["status"] in {"evaluated", "not_evaluated"}
        for item in evaluated_outcomes
    )
    assert Counter(
        item["rule_id"] for item in evaluated_outcomes
    ) == Counter(coverage.selected_rule_ids)

    expected_evaluated = sorted(
        item["rule_id"]
        for item in evaluated_outcomes
        if item["status"] == "evaluated"
    )
    expected_unavailable = sorted(
        (item["rule_id"], item["reason"])
        for item in evaluated_outcomes
        if item["status"] == "not_evaluated"
    )
    assert expected_evaluated, (
        "IT-77R3S2: data constraints must actually be evaluated "
        "for the corrected content."
    )
    assert coverage.evaluated_rule_ids == expected_evaluated
    assert sorted(
        (item.rule_id, item.reason) for item in coverage.not_evaluated
    ) == expected_unavailable
    assert coverage.complete is (not expected_unavailable)

    if expected_unavailable:
        assert corrected_run.data_validation_stage == "INCOMPLETE"
        assert corrected_run.processing_status == "incomplete"
        assert corrected_run.failure is not None
    else:
        assert corrected_run.data_validation_stage == "COMPLETED"
        assert corrected_run.processing_status == "completed"
        assert corrected_run.failure is None

    for finding in corrected_run.findings:
        stored_finding = service.get_finding(finding.finding_id)
        assert stored_finding is not None
        assert stored_finding.model_dump(mode="json") == (
            finding.model_dump(mode="json")
        )

    # Neither the earlier object nor its retrievable evidence may change.
    assert earlier_run.model_dump(mode="json") == earlier_snapshot, (
        "IT-77R3S2: correction must not mutate the earlier failure."
    )
    stored_earlier = service.get_run(earlier_run.run_id)
    assert stored_earlier is not None
    assert stored_earlier.model_dump(mode="json") == earlier_snapshot, (
        "IT-77R3S2: preserve the earlier schema findings, blocked stage, "
        "content identity, and zero-execution coverage."
    )

    stored_corrected = service.get_run(corrected_run.run_id)
    assert stored_corrected is not None
    assert stored_corrected.model_dump(mode="json") == (
        corrected_run.model_dump(mode="json")
    )
    assert SOURCE_XML.read_bytes() == original_fixture_bytes