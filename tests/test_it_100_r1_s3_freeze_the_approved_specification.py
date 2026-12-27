"""IT-100R1S3. Bind release approval to the reviewed workbook and row mapping."""
from hashlib import sha256

import pytest

from app.services import gse_constraint_sources as sources


@pytest.fixture
def revision():
    return {
        "inventory": {
            "digest": sha256(b"published workbook").hexdigest(),
            "worksheet": "Published rules",
            "workbook_rows": [
                {"row": 3, "raw_id": "A"}, {"row": 5, "raw_id": "A"},
                {"row": 6, "raw_id": "B"},
            ],
        },
        "mapping_revision": "review-1",
        "approved_mapping": {3: "area-minimum", 5: "area-maximum", 6: "height"},
    }


def test_manifest_identifies_the_reviewed_inputs_and_included_keys(revision):
    manifest = sources.freeze_approved_specification(**revision)
    assert manifest["workbook_digest"] == revision["inventory"]["digest"]
    assert manifest["worksheet"] == "Published rules"
    assert manifest["mapping_revision"] == "review-1"
    assert sorted(manifest["included_constraint_keys"]) == ["area-maximum", "area-minimum", "height"]
    assert sources.approval_matches(manifest, **revision)


@pytest.mark.parametrize("change", [
    "workbook", "worksheet", "mapping-revision", "constraint-key", "swapped-assignments",
])
def test_changed_inputs_invalidate_the_frozen_approval(revision, change):
    manifest = sources.freeze_approved_specification(**revision)
    mapping = revision["approved_mapping"]
    if change == "workbook":
        revision["inventory"]["digest"] = sha256(b"revised workbook").hexdigest()
    elif change == "worksheet":
        revision["inventory"]["worksheet"] = "Other rules"
    elif change == "mapping-revision":
        revision["mapping_revision"] = "review-2"
    elif change == "constraint-key":
        mapping[6] = "depth"
    else:
        # The set of keys is unchanged, but the reviewed row assignments differ.
        mapping[3], mapping[5] = mapping[5], mapping[3]

    assert not sources.approval_matches(manifest, **revision)
