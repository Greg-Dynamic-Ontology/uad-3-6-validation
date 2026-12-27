"""IT-100R4S2. Keep parent context, namespace identity and source indexes."""
import pytest
from lxml import etree

from app.services import gse_constraint_sources as sources


XML = b"""<m:MESSAGE xmlns:m="urn:report" xmlns:g="urn:agency" xmlns:x="urn:other">
  <m:SUBJECT><m:PROPERTY role="sale"><g:AREA g:unit="subject">10</g:AREA></m:PROPERTY></m:SUBJECT>
  <m:COMPARABLES>
    <m:PROPERTY role="listing"><g:AREA g:unit="listing">20</g:AREA></m:PROPERTY>
    <m:PROPERTY role="sale">
      <x:AREA g:unit="wrong-element">30</x:AREA>
      <g:AREA unit="bare" x:unit="wrong-attribute" g:unit="sqft">40</g:AREA>
    </m:PROPERTY>
  </m:COMPARABLES>
</m:MESSAGE>"""


@pytest.mark.parametrize("suffix, expected", [
    pytest.param("", "40", id="qualified-element"),
    pytest.param("/@g:unit", "sqft", id="qualified-attribute"),
    pytest.param("/@unit", "bare", id="unqualified-attribute"),
])
def test_select_only_the_approved_occurrence_and_replay_its_evidence(tmp_path, suffix, expected):
    file = tmp_path / "freddie-mac" / "Appendix D-1 Sample" / "report.xml"
    file.parent.mkdir(parents=True)
    file.write_bytes(XML)
    inventory = sources.inventory_agency_xml(root=tmp_path, versions={"freddie-mac": "v1"})
    approved = "/m:MESSAGE/m:COMPARABLES/m:PROPERTY[@role='sale']/g:AREA" + suffix
    pair, = sources.plan_applicability(
        root=tmp_path, inventory=inventory, constraints={"sale-area": approved},
        reviewed_non_applicability={},
    )

    assert pair["status"] == "APPLICABLE"
    indexed = "/m:MESSAGE/m:COMPARABLES/m:PROPERTY[2]/g:AREA" + suffix
    assert pair["occurrences"] == [indexed]
    bindings = pair["namespaces"]
    assert bindings["m"] == "urn:report"
    assert bindings["g"] == "urn:agency"
    match, = etree.fromstring(XML).xpath(pair["occurrences"][0], namespaces=bindings)
    assert (str(match) if suffix else match.text) == expected
