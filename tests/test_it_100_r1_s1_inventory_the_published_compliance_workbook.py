"""IT-100R1S1. Inventory the configured published workbook only."""
from hashlib import sha256

import pytest
from openpyxl import Workbook

from app.services import gse_constraint_sources as sources


FIELDS = ("Rule Logic", " xPath", "Severity", "Min Value", "Max Value")
HEADERS = ("Unique ID", "Primary Data Element", "Message ID", "Message Text",
           "Rule Logic", "Severity", "Property Affected", "Report Section",
           "Report Subsection", "Report Label / Value", "Data Point Name / Value",
           " xPath", "Related Value(s)", "Date Format", "Number Format",
           "Min Value", "Max Value")


def row(identifier, **changes):
    values = {"Unique ID": identifier, "Primary Data Element": "AreaMeasure",
              "Rule Logic": "If area is missing", " xPath": "../PROPERTY/AREA/",
              "Severity": "Fatal", "Min Value": "0", "Max Value": "100"}
    values.update(changes)
    return [values.get(key, "") for key in HEADERS]


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    book = tmp_path / "published.xlsx"
    wb = Workbook()
    wb.active.append(["Unrelated cover sheet"])
    sheet = wb.create_sheet("Published rules")
    sheet.append(["Rule inventory"])
    sheet.append(HEADERS)
    sheet.append(row("0100.0007"))
    sheet.append([])
    sheet.append(row(""))
    sheet.append(row("B"))
    sheet.append(row("B"))
    wb.save(book)
    wb.close()
    monkeypatch.setattr(sources, "_read_active_workbook_settings",
                        lambda configuration_path: (book, sheet.title))
    report = sources.inventory_constraint_sources(configuration_path=tmp_path / "configuration.ttl")
    assert report["digest"] == sha256(book.read_bytes()).hexdigest()
    assert report["workbook"] == str(book)
    assert report["worksheet"] == sheet.title
    return report


def test_preserve_identifiers_and_physical_rows(inventory):
    assert [(r["sheet"], r["row"], r["raw_id"]) for r in inventory["workbook_rows"]] == [
        ("Published rules", 3, "0100.0007"), ("Published rules", 5, ""),
        ("Published rules", 6, "B"), ("Published rules", 7, "B"),
    ]


def test_report_ambiguous_rows(inventory):
    assert inventory["blank_ids"] == [5]
    assert inventory["duplicates"] == {"B": [6, 7]}


@pytest.mark.parametrize("field", FIELDS)
def test_preserve_governed_field(inventory, field):
    assert inventory["workbook_rows"][0]["fields"][field] == row("0100.0007")[HEADERS.index(field)]
