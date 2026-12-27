"""IT-100R4S1. Exercise the same data point in three separate comparables."""
from lxml import etree
import pytest

from app.services import gse_constraint_sources as sources


ORIGINAL = (
    b"<MESSAGE><COMPARABLES>"
    b'<PROPERTY id="A"><AREA>100</AREA></PROPERTY>'
    b'<PROPERTY id="B"><AREA>100</AREA></PROPERTY>'
    b'<PROPERTY id="C"><AREA>300</AREA></PROPERTY>'
    b"</COMPARABLES></MESSAGE>"
)
PATH = "/MESSAGE/COMPARABLES/PROPERTY/AREA"


@pytest.mark.parametrize("variant, value", [("valid", "200"), ("invalid", "-1")])
def test_each_comparable_gets_an_independent_variant(tmp_path, variant, value):
    file = tmp_path / "fannie-mae" / "Appendix D-1 Sample" / "report.xml"
    file.parent.mkdir(parents=True)
    file.write_bytes(ORIGINAL)
    inventory = sources.inventory_agency_xml(root=tmp_path, versions={"fannie-mae": "v1"})
    pair, = sources.plan_applicability(
        root=tmp_path, inventory=inventory, constraints={"area-minimum": PATH},
        reviewed_non_applicability={},
    )
    paths = [f"/MESSAGE/COMPARABLES/PROPERTY[{i}]/AREA" for i in range(1, 4)]
    assert pair["occurrences"] == paths

    cases = sources.plan_occurrence_variants(
        original_xml=ORIGINAL, pair=pair, variants={variant: value},
    )

    assert len(cases) == 3
    assert len({case["occurrence_key"] for case in cases}) == 3
    assert {case["path"] for case in cases} == set(paths)
    for case in cases:
        assert case["occurrence_key"]
        assert case["variant"] == variant
        # Two original values are identical. A value-based replacement would
        # change both, so compare the entire document against an indexed edit.
        expected = etree.fromstring(ORIGINAL)
        target, = expected.xpath(case["path"])
        target.text = value
        actual = etree.fromstring(case["derived_xml"])
        assert etree.tostring(actual, method="c14n") == etree.tostring(expected, method="c14n")
    assert file.read_bytes() == ORIGINAL
