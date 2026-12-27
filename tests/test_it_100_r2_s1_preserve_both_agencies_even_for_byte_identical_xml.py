"""IT-100R2S1. Identical XML content must not collapse agency evidence."""
from hashlib import sha256

from app.services import gse_constraint_sources as sources


def test_preserve_both_agencies_even_for_byte_identical_xml(tmp_path):
    versions = {"fannie-mae": "sample-v1", "freddie-mac": "sample-v2"}
    expected = set()
    for agency, version in versions.items():
        for number in range(12):
            relative = f"Appendix D-1 Sample {number}/appraisal.xml"
            path = tmp_path / agency / relative
            path.parent.mkdir(parents=True)
            # Matching pairs have identical bytes and agency-relative paths.
            content = f'<MESSAGE><REPORT id="{number}"/></MESSAGE>'.encode()
            path.write_bytes(content)
            expected.add((agency, relative, version, sha256(content).hexdigest()))

    records = sources.inventory_agency_xml(root=tmp_path, versions=versions)

    assert len(records) == 24
    assert {
        (r["agency"], r["relative_path"], r["version"], r["digest"])
        for r in records
    } == expected
    assert len({r["source_id"] for r in records}) == 24

    # Recording one result must never change another source's evidence.
    for record in records:
        assert record["baseline"] == {}
        assert record["coverage"] == {}
        record["baseline"]["report"] = record["source_id"]
        record["coverage"]["area"] = record["source_id"]
    for record in records:
        assert record["baseline"] == {"report": record["source_id"]}
        assert record["coverage"] == {"area": record["source_id"]}
