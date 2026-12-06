"""IT-77R3S1: Report schema rejection without claiming data execution."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4
from xml.etree import ElementTree as ET

from playwright.sync_api import expect

from app import main as main_module
from app.services import validation as validation_module

# Reuse the isolated server, permitted customer, temporary store, and spies.
# Import only the fixture so the R2S2 tests are not collected here.
from tests.test_it_77_r2_s2_enforce_schema_gate_through_customer_paths import (
    schema_gate_customer_app,
)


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


def test_it_77_r3_s1_report_blocked_data_checks_without_claiming_coverage(
    schema_gate_customer_app,
    browser,
):
    state = schema_gate_customer_app
    base = state["base"]
    account_id = state["account_id"]
    query = urlencode({"customer_account_id": account_id})

    assert SOURCE_XML.is_file(), (
        f"SETUP: required appraisal fixture is missing: {SOURCE_XML}"
    )
    original_bytes = SOURCE_XML.read_bytes()
    root = ET.fromstring(original_bytes)
    valuation_analysis = next(
        root.iter(
            f"{{{validation_module.NAMESPACE}}}VALUATION_ANALYSIS"
        ),
        None,
    )
    assert valuation_analysis is not None, (
        "SETUP: the report must contain the expected UAD context."
    )

    ET.SubElement(
        valuation_analysis,
        (
            f"{{{validation_module.NAMESPACE}}}"
            "IT77R3S1_UNDECLARED_SCHEMA_ELEMENT"
        ),
    ).text = "Deliberate schema violation"

    xml_text = ET.tostring(root, encoding="unicode")
    content = xml_text.encode("utf-8")
    content_hash = sha256(content).hexdigest()
    package_name = "IT-77R3S1-schema-invalid.xml"
    schema_hash = sha256(
        validation_module.UAD36_SCHEMA_PATH.read_bytes()
    ).hexdigest()

    # Establish the Given independently with the real schema validator.
    reference = validation_module.validate_uad36_xml_bytes(
        package_name=package_name,
        xml_bytes=content,
    )
    assert reference.well_formed is True
    assert reference.schema_valid is False, (
        "SETUP: the prepared report must fail the governed schema."
    )
    assert reference.findings
    expected_schema_findings = [
        finding.model_dump(mode="json")
        for finding in reference.findings
    ]
    state["schema_spy"].reset_mock()

    context = browser.new_context()
    context.set_default_timeout(30000)
    context.add_cookies(
        [
            {
                "name": main_module.SESSION_COOKIE_NAME,
                "value": state["session_token"],
                "url": base,
            }
        ]
    )

    try:
        identity_response = context.request.get(base + "/account/context")
        assert identity_response.status == 200
        identity = identity_response.json()
        assert identity["user_account_id"] == state["user_id"]
        assert any(
            account["customer_account_id"] == account_id
            and account["can_validate"]
            for account in identity["accounts"]
        ), "SETUP: the customer must have active validation permission."
        assert state["cycle_store"].available_credits(account_id) == 1

        submitted = context.request.post(
            base + "/validation-cycles?" + query,
            data={
                "customer_account_id": account_id,
                "package_name": package_name,
                "xml_text": xml_text,
            },
            headers={"Idempotency-Key": "it77-r3s1-" + uuid4().hex},
            timeout=180000,
        )
        assert submitted.status == 201, (
            "SETUP: IT-77R2S2 must retain the schema-rejection result; "
            f"got HTTP {submitted.status}."
        )
        cycle_id = submitted.json()["validation_cycle_id"]
        detail_url = base + f"/validation-cycles/{cycle_id}?" + query

        retrieved = context.request.get(detail_url)
        assert retrieved.status == 200
        detail = retrieved.json()
        result = detail["current_result"]
        assert result is not None

        run = result["validation_run"]
        schema = run["schema"]
        coverage = run["coverage"]

        # Retain actual schema findings without fabricating data findings.
        assert schema["well_formed"] is True
        assert schema["schema_valid"] is False
        assert schema["findings"] == expected_schema_findings, (
            "IT-77R3S1: retain the actual schema rejection findings."
        )
        assert run["findings"] == [], (
            "IT-77R3S1: blocked data checks must not produce data findings."
        )
        assert result["findings"] == expected_schema_findings, (
            "IT-77R3S1: the customer result must contain the schema "
            "findings without invented findings from blocked data checks."
        )

        # Confirm the evidence behind the reporting claim.
        assert state["validation_spy"].call_count == 1
        state["schema_spy"].assert_called_once_with(
            package_name=package_name,
            xml_bytes=content,
        )
        assert state["evaluator_spy"].call_count == 0, (
            "IT-77R3S1: data evaluation must actually remain unexecuted."
        )

        assert run["data_validation_stage"] == "NOT_RUN_SCHEMA_GATE"
        assert run["passed"] is False
        assert result["passed"] is False

        # Record the selected constraints as blocked, never evaluated.
        assert coverage["selected_rule_ids"], (
            "SETUP: this scenario requires selected data constraints."
        )
        assert coverage["evaluated_rule_ids"] == [], (
            "IT-77R3S1: coverage must report zero evaluated data constraints."
        )
        assert coverage["complete"] is False, (
            "IT-77R3S1: blocked data checks do not constitute complete "
            "data-validation coverage."
        )
        assert Counter(
            item["rule_id"] for item in coverage["not_evaluated"]
        ) == Counter(coverage["selected_rule_ids"]), (
            "IT-77R3S1: account for every selected data constraint "
            "as not evaluated, without omissions or duplicates."
        )
        for item in coverage["not_evaluated"]:
            reason = item["reason"].lower()
            assert "schema" in reason and "fail" in reason, (
                "IT-77R3S1: explain that each blocked check did not run "
                "because schema validation failed."
            )

        # The outer lifecycle result must not contradict the embedded run.
        assert result["constraint_sets"]
        for constraint_set in result["constraint_sets"]:
            assert constraint_set["evaluated_rule_ids"] == [], (
                "IT-77R3S1: outer result metadata must not claim that "
                "selected data constraints were evaluated."
            )
        scope = result["evaluation_scope"]
        assert scope["data_validation_stage"] == "NOT_RUN_SCHEMA_GATE"
        explanation = scope["business_rules"].lower()
        assert "not evaluated" in explanation
        assert "schema" in explanation
        assert "fail" in explanation

        # Identify the submitted content and the governed schema.
        assert run["package_name"] == package_name
        assert run["source_sha256"] == content_hash
        assert schema["schema_name"] == reference.schema_name
        assert schema["schema_version"] == validation_module.UAD36_SCHEMA_VERSION
        assert schema["sha256"] == schema_hash
        assert result["schema"]["version"] == schema["schema_version"]
        assert result["schema"]["sha256"] == schema_hash

        saved_run = context.request.get(
            base + "/validation-runs/" + run["run_id"]
        )
        assert saved_run.status == 200
        assert saved_run.json() == run

        # The customer page must explain the gate and show schema findings.
        page = context.new_page()
        navigation = page.goto(
            base + "/validation/?" + urlencode(
                {
                    "customer_account_id": account_id,
                    "validation_cycle_id": cycle_id,
                }
            ),
            wait_until="domcontentloaded",
        )
        assert navigation is not None and navigation.status == 200

        panel = page.locator(
            f'[data-validation-cycle-id="{cycle_id}"]'
        )
        expect(panel).to_be_visible()

        explanation_panel = panel.get_by_test_id("schema-gate-explanation")
        expect(explanation_panel).to_be_visible()
        explanation_text = explanation_panel.inner_text().lower()
        assert "schema" in explanation_text
        assert "fail" in explanation_text
        assert "data validation was not run" in explanation_text

        stage = panel.get_by_test_id("data-validation-stage")
        expect(stage).to_be_visible()
        expect(stage).to_have_attribute("data-stage", "NOT_RUN_SCHEMA_GATE")

        # Assert each real schema message appears in the rendered result.
        for finding in expected_schema_findings:
            message = finding.get("message") or finding.get("finding")
            assert isinstance(message, str) and message.strip(), (
                "SETUP: a schema finding must have a displayable message."
            )
            expect(panel).to_contain_text(message)

        page_text = panel.inner_text()
        assert (
            "The production engine performed the governed XSD assessment "
            "and the selected supported workbook rules."
        ) not in page_text, (
            "IT-77R3S1: the browser must not claim blocked workbook "
            "rules were performed."
        )

        # Inspect the actual coverage rendered in the expandable details.
        details = panel.locator("details")
        details.locator("summary").click()
        expect(details.locator("pre")).to_be_visible()
        displayed_coverage = details.locator("pre").inner_text()
        import json

        assert json.loads(displayed_coverage) == result["constraint_sets"]

        # Presentation must not change the recorded result or invoke checks.
        after_view = context.request.get(detail_url)
        assert after_view.status == 200
        assert after_view.json() == detail
        assert state["evaluator_spy"].call_count == 0

    finally:
        context.close()
        assert SOURCE_XML.read_bytes() == original_bytes