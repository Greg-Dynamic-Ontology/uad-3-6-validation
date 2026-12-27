"""IT-100R5S1. Define the expected finding before submitting a generated case."""
from unittest.mock import patch

import pytest
from lxml import etree

from app.services import gse_constraint_sources as sources


@pytest.mark.parametrize("condition, variant, value, flag, violation", [
    ("allowed values", "allowed value", "Blue", "Y", False),
    ("allowed values", "disallowed value", "Green", "Y", True),
    ("required data", "remove the required data point", None, "Y", True),
    ("inclusive minimum", "exactly the minimum", "1.25", "Y", False),
    ("inclusive minimum", "one permitted step below", "1.20", "Y", True),
    ("inclusive maximum", "exactly the maximum", "9.75", "Y", False),
    ("inclusive maximum", "one permitted step above", "9.80", "Y", True),
    ("exclusive minimum", "exactly the minimum", "1.25", "Y", True),
    ("exclusive maximum", "exactly the maximum", "9.75", "Y", True),
    ("conditional requirement", "condition true and data present", "5", "Y", False),
    ("conditional requirement", "condition true and data missing", None, "Y", True),
    ("conditional requirement", "condition false and data missing", None, "N", False),
])
def test_generate_case_from_reviewed_specification(condition, variant, value, flag, violation):
    xml = (
        b"<MESSAGE><PROPERTY><FLAG>Y</FLAG><VALUE>7</VALUE></PROPERTY>"
        b"<PROPERTY><FLAG>Y</FLAG><VALUE>5</VALUE></PROPERTY></MESSAGE>"
    )
    path = "/MESSAGE/PROPERTY[2]/VALUE"
    specification = {
        "condition": condition, "constraint_key": "reviewed-rule",
        "message_id": "M1", "severity": "Fatal",
    }
    if condition == "allowed values":
        specification.update(allowed_values=["Blue", "Red"], disallowed_value="Green")
    elif condition.endswith(("minimum", "maximum")):
        specification.update(minimum="1.25", maximum="9.75", step="0.05")
    elif condition == "conditional requirement":
        specification.update(condition_path="/MESSAGE/PROPERTY[2]/FLAG",
                             true_value="Y", false_value="N")

    with patch("app.services.required_data.evaluate_required_data",
               side_effect=AssertionError("UAD must not determine the expected outcome")) as evaluator:
        case = sources.generate_specification_variant(
            original_xml=xml, path=path, specification=specification, variant=variant,
        )
        evaluator.assert_not_called()

    expected = {"constraint_key": "reviewed-rule", "message_id": "M1",
                "severity": "Fatal", "path": path}
    assert case["expected_findings"] == ([expected] if violation else [])
    document = etree.fromstring(case["derived_xml"])
    assert document.xpath("/MESSAGE/PROPERTY[1]/VALUE/text()") == ["7"]
    assert document.xpath("/MESSAGE/PROPERTY[1]/FLAG/text()") == ["Y"]
    assert document.xpath("/MESSAGE/PROPERTY[2]/FLAG/text()") == [flag]
    if value is None:
        assert document.xpath(path) == []
    else:
        assert document.xpath(path + "/text()") == [value]
