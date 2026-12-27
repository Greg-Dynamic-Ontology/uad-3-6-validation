"""IT-100R11S1. Delay is an explicit run setting, independent of suite generation."""
import json
from hashlib import sha256
from unittest.mock import Mock, patch

import httpx
import pytest

from app.railway_worker import CampaignWorker
from app.services import gse_constraint_sources as sources


@pytest.fixture
def campaign(tmp_path):
    xml = b"<MESSAGE><AREA>5</AREA></MESSAGE>"
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "case.xml").write_bytes(xml)
    manifest = suite / "manifest.json"
    manifest.write_text(json.dumps({
        "revision": "approved-revision",
        "cases": [{"case_id": "case-1", "status": "READY", "xml_path": "case.xml",
                   "xml_digest": sha256(xml).hexdigest()}],
    }), encoding="utf-8")
    host = Mock(side_effect=AssertionError("No submission during run configuration"))
    worker = CampaignWorker(tmp_path / "worker.sqlite3", "synthetic-token", httpx.MockTransport(host))
    return worker, manifest, host


@pytest.mark.parametrize("delay", [0, 1, 2.5])
def test_store_explicit_delay_without_regenerating_xml(campaign, delay):
    worker, manifest, host = campaign
    before = {p.name: p.read_bytes() for p in manifest.parent.iterdir()}
    with patch.object(sources, "generate_deployment_suite",
                      side_effect=AssertionError("Pacing must not rebuild the suite")):
        worker.start_run(run_id="run-1", manifest_path=manifest, delay_seconds=delay)

    restarted = CampaignWorker(worker.storage_path, "synthetic-token", httpx.MockTransport(host))
    config = restarted.run_configuration("run-1")
    assert config["delay_seconds"] == delay
    assert config["revision"] == "approved-revision"
    assert {p.name: p.read_bytes() for p in manifest.parent.iterdir()} == before
    host.assert_not_called()


@pytest.mark.parametrize("options", [
    pytest.param({}, id="omitted"),
    pytest.param({"delay_seconds": None}, id="null"),
    pytest.param({"delay_seconds": -0.01}, id="negative"),
    pytest.param({"delay_seconds": "later"}, id="nonnumeric"),
    pytest.param({"delay_seconds": True}, id="boolean"),
    pytest.param({"delay_seconds": float("nan")}, id="nan"),
    pytest.param({"delay_seconds": float("inf")}, id="positive-infinity"),
    pytest.param({"delay_seconds": float("-inf")}, id="negative-infinity"),
])
def test_invalid_delay_prevents_first_submission(campaign, options):
    worker, manifest, host = campaign
    with pytest.raises((TypeError, ValueError), match="(?i)delay"):
        worker.start_run(run_id="invalid", manifest_path=manifest, **options)
    host.assert_not_called()
