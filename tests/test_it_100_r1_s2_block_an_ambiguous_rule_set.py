"""IT-100R1S2. Require reviewed dispositions before release publication."""
from unittest.mock import Mock

import pytest
from openpyxl import Workbook

from app.services import gse_constraint_sources as sources


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    def build(*identifiers):
        book = Workbook()
        sheet = book.active
        sheet.title = "Published rules"
        headers = sorted(sources.REQUIRED_CONSTRAINT_HEADERS | {"Unique ID", "Rule Logic"})
        sheet.append(headers)
        sheet.append([])  # Physical row numbers must survive gaps.
        for identifier in identifiers:
            fields = {"Unique ID": identifier, "Rule Logic": "Area is required"}
            sheet.append([fields.get(key, "") for key in headers])
        path = tmp_path / "published.xlsx"
        book.save(path)
        book.close()
        monkeypatch.setattr(sources, "_read_active_workbook_settings",
                            lambda configuration_path: (path, sheet.title))
        return sources.inventory_constraint_sources(configuration_path=tmp_path / "configuration.ttl")

    return build


@pytest.mark.parametrize(
    "identifiers, discrepancies, expected",
    [
        pytest.param(("A", "B"), {4: "Conflicting limits"}, {4: "Conflicting limits"},
                     id="unresolved-workbook-discrepancy"),
        pytest.param(("A", ""), {}, {4: "blank_identifier"}, id="blank-identifier"),
        pytest.param(("A", "B", "A"), {}, {3: "repeated_identifier", 5: "repeated_identifier"},
                     id="every-repeated-row"),
    ],
)
def test_block_unresolved_rows(inventory, identifiers, discrepancies, expected):
    publish = Mock()
    result = sources.request_release_generation(
        inventory=inventory(*identifiers), discrepancies=discrepancies,
        approved_mapping=None, publish=publish,
    )
    publish.assert_not_called()
    assert result["blocked_rows"] == expected


@pytest.mark.parametrize("complete", [False, True], ids=["partial-approval", "complete-approval"])
def test_require_disposition_for_every_affected_row(inventory, complete):
    report = inventory("A", "A")
    mapping = {3: "area-minimum"}
    if complete:
        mapping[4] = "area-maximum"
    publish = Mock()
    result = sources.request_release_generation(
        inventory=report, discrepancies={}, approved_mapping=mapping, publish=publish,
    )
    if complete:
        assert result["blocked_rows"] == {}
        publish.assert_called_once()
    else:
        publish.assert_not_called()
        assert result["blocked_rows"] == {4: "repeated_identifier"}
