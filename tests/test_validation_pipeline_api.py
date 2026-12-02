"""API acceptance tests for the UI-facing validation pipeline."""

from pathlib import Path

from fastapi.testclient import TestClient

from app import main as main_module
from app.main import app


client = TestClient(app)


def test_pipeline_runs_selected_stage_from_one_uploaded_appraisal(monkeypatch) -> None:
    """The Developer UI submits one file and one pipeline choice to Python."""
    # Select the actual Developer profile for these detailed-response assertions.
    # monkeypatch restores the previous configuration after this test.
    configuration = (
        Path(main_module.__file__).resolve().parents[1]
        / "config" / "configuration.developer.ttl"
    )
    assert configuration.is_file(), "SETUP: Developer configuration must exist."
    monkeypatch.setattr(app.state, "configuration_file", configuration)
    profile = client.get("/configuration/experience")
    assert profile.status_code == 200
    assert profile.json()["shows_pipeline_stages"] is True

    xml_bytes = b"""<?xml version="1.0" encoding="UTF-8"?>
<uad:MESSAGE xmlns:uad="https://example.com/uad#" />
"""

    response = client.post(
        "/validate/uad36/pipeline",
        data={"pipeline": "rdf-projection"},
        files={
            "file": (
                "appraisal.xml",
                xml_bytes,
                "application/xml",
            )
        },
    )

    assert response.status_code == 200

    report = response.json()

    assert report["package_name"] == "appraisal.xml"
    assert report["pipeline"] == "rdf-projection"
    assert report["status"] == "completed"
    assert report["stages"] == [
        {
            "name": "rdf-projection",
            "status": "completed",
            "artifacts": {
                "rdf_triple_count": 1,
            },
        }
    ]
