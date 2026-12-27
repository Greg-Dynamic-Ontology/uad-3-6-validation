"""IT-100R5S3. Retain applicable cases even when generation cannot proceed."""
import pytest

from app.services import gse_constraint_sources as sources


def request_for(key, variant, **rule):
    return {
        "source_id": "agency-sample",
        "path": "/MESSAGE/PROPERTY[2]/VALUE",
        "variant": variant,
        "specification": {
            "constraint_key": key, "message_id": "M1", "severity": "Fatal", **rule,
        },
    }


@pytest.mark.parametrize("request_data, expected_status", [
    pytest.param(
        request_for("aggregate", "exceed total", condition="cross-record aggregate"),
        "NOT IMPLEMENTED", id="missing-generator",
    ),
    pytest.param(
        request_for("color", "disallowed value", condition="allowed values",
                    allowed_values=["Blue", "Red"], disallowed_value="Blue"),
        "BLOCKED", id="contradictory-reviewed-values",
    ),
    pytest.param(
        request_for("minimum", "one permitted step below", condition="inclusive minimum",
                    minimum="1.25"),
        "BLOCKED", id="missing-reviewed-step",
    ),
])
def test_retain_unresolved_case_and_continue_planning(request_data, expected_status):
    xml = b"<MESSAGE><PROPERTY><VALUE>1</VALUE></PROPERTY><PROPERTY><VALUE>2</VALUE></PROPERTY></MESSAGE>"
    supported = request_for("required", "remove the required data point", condition="required data")
    plan = sources.plan_specification_cases(original_xml=xml, requests=[request_data, supported])

    assert len(plan["cases"]) == 2
    cases = {case["constraint_key"]: case for case in plan["cases"]}
    retained = cases[request_data["specification"]["constraint_key"]]
    assert retained["status"] == expected_status
    assert retained["reason"].strip()
    for field in ("source_id", "path", "variant"):
        assert retained[field] == request_data[field]
    assert retained.get("derived_xml") is None
    assert cases["required"]["derived_xml"]
    assert plan["counts"][expected_status] == 1
    assert plan["counts"].get("PASS", 0) == 0
    assert plan["counts"].get("NOT APPLICABLE", 0) == 0
