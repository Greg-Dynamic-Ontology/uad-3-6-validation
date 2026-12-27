"""IT-100R6S1. Synthetic prerequisites must not inflate original coverage."""
from lxml import etree


from app.services import gse_constraint_sources as sources


ORIGINAL = b'<MESSAGE><PROPERTY id="A"/><PROPERTY id="B"/></MESSAGE>'
PARENT = "/MESSAGE/PROPERTY[2]/GARAGE"
TARGET = PARENT + "/AREA"


def build_plan():
    return sources.plan_synthetic_pair(
        original_xml=ORIGINAL,
        specification={
            "constraint_key": "garage-area",
            "condition": "conditional requirement",
            "condition_path": PARENT + "/ATTACHED",
            "true_value": "Y",
            "present_value": "200",
            "message_id": "M1",
            "severity": "Fatal",
        },
        parent_path="/MESSAGE/PROPERTY[2]",
        prerequisite_xml=b"<GARAGE><ATTACHED>Y</ATTACHED></GARAGE>",
        target_path=TARGET,
    )


def test_paired_variants_share_only_the_constructed_prerequisite():
    plan = build_plan()
    cases = {case["variant"]: case for case in plan["cases"]}
    assert len(plan["cases"]) == 2
    assert set(cases) == {"present", "missing"}
    for name, case in cases.items():
        expected = etree.fromstring(ORIGINAL)
        garage = etree.SubElement(expected[1], "GARAGE")
        etree.SubElement(garage, "ATTACHED").text = "Y"
        if name == "present":
            etree.SubElement(garage, "AREA").text = "200"
        actual = etree.fromstring(case["derived_xml"])
        assert etree.tostring(actual, method="c14n") == etree.tostring(expected, method="c14n")


def test_prerequisite_edits_are_separate_from_target_edits():
    plan = build_plan()
    cases = {case["variant"]: case for case in plan["cases"]}
    prerequisites = cases["missing"]["prerequisite_edits"]
    assert prerequisites == cases["present"]["prerequisite_edits"]
    assert {edit["path"] for edit in prerequisites} == {PARENT, PARENT + "/ATTACHED"}
    assert cases["missing"]["target_edits"] == []
    assert cases["present"]["target_edits"] == [
        {"path": TARGET, "before": None, "after": "200"}
    ]


def test_synthetic_cases_do_not_increase_original_occurrence_count():
    plan = build_plan()
    assert plan["original_occurrence_count"] == 0
    assert plan["synthetic_case_count"] == 2
    assert all(case["synthetic"] is True for case in plan["cases"])
