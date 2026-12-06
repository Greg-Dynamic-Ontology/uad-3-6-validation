"""IT-77R1S1: evaluate data constraints after schema validation passes.

Uses the existing controlled IT-46 XML fixtures and the real schema/data
validators. Wrappers observe calls and results without replacing outcomes.

No browser, WorkOS sign-in, development credit, or running UAD server is
required. The governed schema and constraint-source files must be available.

A missing fixture or a fixture that fails schema validation is SETUP failure,
not a behavioral RED for this scenario.
"""

from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from app.models.enums import Severity
from app.models.validation import ValidationRequest
from app.services import validation as validation_module


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "it_46" / "r1" / "s1"

BLOCKING_SEVERITIES = {
    Severity.ERROR,
    Severity.CRITICAL,
    Severity.FATAL,
}


@pytest.mark.parametrize(
    "filename, requires_data_error",
    [
        ("SF1_Appraisal_v1.4.xml", False),
        ("0100.0007-UAD1001-missing-AddressLineText.xml", True),
    ],
    ids=["schema-valid-report", "schema-valid-with-data-error"],
)
def test_it_77_r1_s1_evaluate_data_after_schema_passes(
    monkeypatch,
    required_data_baseline_clock,
    filename,
    requires_data_error,
):
    fixture = FIXTURES / filename
    assert fixture.is_file(), (
        f"SETUP: the controlled IT-46 XML fixture is missing: {fixture}"
    )

    original = fixture.read_bytes()
    xml_text = original.decode("utf-8-sig")
    submitted_bytes = xml_text.encode("utf-8")
    expected_tree = ET.tostring(ET.fromstring(xml_text), encoding="unicode")

    real_schema_validator = validation_module.validate_uad36_xml_bytes
    real_data_evaluator = validation_module.evaluate_required_data

    # Establish the Given independently using the real governed schema.
    prerequisite = real_schema_validator(
        package_name=filename,
        xml_bytes=submitted_bytes,
    )
    assert prerequisite.well_formed is True, (
        "SETUP: this scenario requires well-formed XML."
    )
    assert prerequisite.schema_valid is True, (
        "SETUP: this scenario requires a schema-valid fixture. "
        "A schema-invalid fixture belongs to IT-77R1S2."
    )

    selected_ids = sorted(
        row["Message ID"]
        for row in validation_module.load_required_rules()
    )
    assert selected_ids, "SETUP: selected data constraints must be nonempty."

    source = validation_module.read_active_compliance_workbook_rows(
        configuration_path=validation_module.ROOT
        / "config"
        / "configuration.ttl",
    )

    events = []
    schema_reports = []
    observed_outcomes = []
    observed_findings = []
    observed_scopes = []

    def observe_schema(*args, **kwargs):
        events.append("schema-start")
        assert kwargs["package_name"] == filename
        assert kwargs["xml_bytes"] == submitted_bytes

        report = real_schema_validator(*args, **kwargs)
        schema_reports.append(report)

        assert report.well_formed is True
        assert report.schema_valid is True
        events.append("schema-pass")
        return report

    def observe_data(root, investor_scope, *, evaluation_coverage):
        # Assert inside the call: a later schema pass cannot satisfy ordering.
        assert events == ["schema-start", "schema-pass"], (
            "IT-77R1S1: schema validation must finish successfully "
            "before data evaluation begins."
        )
        assert len(schema_reports) == 1
        assert schema_reports[0].schema_valid is True
        assert ET.tostring(root, encoding="unicode") == expected_tree, (
            "The data evaluator must receive the submitted XML content."
        )

        events.append("data-start")
        observed_scopes.append(investor_scope)

        findings = list(
            real_data_evaluator(
                root,
                investor_scope,
                evaluation_coverage=evaluation_coverage,
            )
        )
        observed_outcomes.extend(deepcopy(evaluation_coverage))
        observed_findings.extend(
            finding.model_dump() for finding in findings
        )
        events.append("data-finish")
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

    request = ValidationRequest(
        package_name=filename,
        xml_text=xml_text,
    )
    service = validation_module.ValidationService()
    run = service.validate(request)

    assert events == [
        "schema-start",
        "schema-pass",
        "data-start",
        "data-finish",
    ], "IT-77R1S1: schema and data stages must run once in the required order."
    assert observed_scopes == [request.investor_scope]

    assert run.package_name == filename
    assert run.source_sha256 == sha256(submitted_bytes).hexdigest()
    assert run.schema_assessment is not None
    assert run.schema_assessment.well_formed is True
    assert run.schema_assessment.schema_valid is True
    assert run.schema_assessment.schema_version == (
        validation_module.UAD36_SCHEMA_VERSION
    )
    assert run.schema_assessment.sha256 == sha256(
        validation_module.UAD36_SCHEMA_PATH.read_bytes()
    ).hexdigest()

    coverage = run.coverage
    assert coverage is not None
    assert coverage.selected_rule_ids == selected_ids
    assert coverage.source_rule_count == len(source.rows)
    assert coverage.unselected_rule_ids == sorted(
        {row["Message ID"] for row in source.rows} - set(selected_ids)
    )
    assert coverage.constraint_set.source_document == str(source.workbook_path)
    assert coverage.constraint_set.source_sheet == source.worksheet_name
    assert coverage.constraint_set.sha256 == sha256(
        source.workbook_path.read_bytes()
    ).hexdigest()

    # Coverage must account for the actual selected-rule outcomes, including
    # applicability decisions made by the real evaluator.
    assert Counter(item["rule_id"] for item in observed_outcomes) == Counter(
        selected_ids
    ), "Every selected constraint must produce exactly one coverage outcome."

    assert all(
        item["status"] in {"evaluated", "not_evaluated"}
        for item in observed_outcomes
    ), "The evaluator returned an unrecognized coverage disposition."

    expected_evaluated = sorted(
        item["rule_id"]
        for item in observed_outcomes
        if item["status"] == "evaluated"
    )
    expected_unavailable = sorted(
        (item["rule_id"], item["reason"])
        for item in observed_outcomes
        if item["status"] == "not_evaluated"
    )

    assert expected_evaluated, (
        "IT-77R1S1: a schema pass must lead to actual data evaluation."
    )
    assert coverage.evaluated_rule_ids == expected_evaluated
    assert sorted(
        (item.rule_id, item.reason)
        for item in coverage.not_evaluated
    ) == expected_unavailable
    assert coverage.complete is (not expected_unavailable)

    assert [finding.model_dump() for finding in run.findings] == (
        observed_findings
    ), "The result must preserve the actual data-evaluator findings."

    blocking_findings = [
        finding
        for finding in run.findings
        if finding.severity in BLOCKING_SEVERITIES
    ]

    if requires_data_error:
        assert blocking_findings, (
            "The controlled missing-address report must demonstrate a "
            "data-validation error despite passing its schema."
        )
        assert run.passed is False, (
            "IT-77R1S1: schema success alone must not produce an "
            "overall passing result."
        )

    if expected_unavailable:
        assert run.processing_status == "incomplete"
        assert run.failure is not None
        assert run.passed is False
    else:
        assert run.processing_status == "completed"
        assert run.failure is None
        assert run.passed is (not blocking_findings)

    assert service.get_run(run.run_id) is run
    assert fixture.read_bytes() == original, (
        "The controlled source XML fixture must remain unchanged."
    )