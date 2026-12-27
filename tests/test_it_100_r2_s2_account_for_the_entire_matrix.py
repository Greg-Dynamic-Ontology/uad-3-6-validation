"""IT-100R2S2. Account for every approved constraint and agency source pair."""
from itertools import product

from app.services import gse_constraint_sources as sources


def test_account_for_the_entire_matrix(tmp_path):
    versions = {"fannie-mae": "v1", "freddie-mac": "v1"}
    for agency in versions:
        folder = tmp_path / agency / "Appendix D-1 Sample"
        folder.mkdir(parents=True)
        (folder / "report.xml").write_text(
            "<MESSAGE><AREA>10</AREA><AREA>20</AREA></MESSAGE>", encoding="utf-8"
        )
    inventory = sources.inventory_agency_xml(root=tmp_path, versions=versions)
    ids = {r["agency"]: r["source_id"] for r in inventory}
    constraints = {
        "area-minimum": "/MESSAGE/AREA",
        "area-maximum": "/MESSAGE/AREA",
        "garage-size": "/MESSAGE/GARAGE/SIZE",
        "unresolved": "/MESSAGE/AREA[",
    }
    absent = ("garage-size", ids["fannie-mae"])
    reason = "Reviewed sample has no garage."
    matrix = sources.plan_applicability(
        root=tmp_path, inventory=inventory, constraints=constraints,
        reviewed_non_applicability={absent: reason},
    )

    pairs = {(row["constraint_key"], row["source_id"]): row for row in matrix}
    assert len(matrix) == len(pairs) == len(constraints) * len(inventory)
    assert set(pairs) == set(product(constraints, ids.values()))
    for key in ("area-minimum", "area-maximum"):
        for source_id in ids.values():
            row = pairs[key, source_id]
            assert row["status"] == "APPLICABLE"
            assert sorted(row["occurrences"]) == ["/MESSAGE/AREA[1]", "/MESSAGE/AREA[2]"]

    assert pairs[absent]["status"] == "NOT APPLICABLE"
    assert pairs[absent]["reason"] == reason
    # A review belongs only to its source, even when the file bytes match.
    unreviewed = pairs["garage-size", ids["freddie-mac"]]
    assert unreviewed["status"] == "BLOCKED"
    assert unreviewed["reason"].strip()
    for source_id in ids.values():
        unresolved = pairs["unresolved", source_id]
        assert unresolved["status"] == "BLOCKED"
        assert "path" in unresolved["reason"].lower()
