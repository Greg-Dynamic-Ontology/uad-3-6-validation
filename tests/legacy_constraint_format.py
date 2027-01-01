"""Temporary input for legacy CSV parser tests, including collection-time cases."""
import csv
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from app.services.gse_constraint_sources import read_active_compliance_workbook_rows


@lru_cache(maxsize=1)
def legacy_constraint_csv():
    config = Path(__file__).resolve().parents[1] / "config/configuration.ttl"
    rows = read_active_compliance_workbook_rows(config).rows
    directory = TemporaryDirectory(prefix="legacy-format-")
    path = Path(directory.name) / "data-constraints.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return directory, path
