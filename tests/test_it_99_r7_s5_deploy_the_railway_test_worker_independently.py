"""IT-99R7S5. Offline Railway service adapter and protected QA HTTP boundary."""
from contextlib import closing
import json
import sqlite3

import httpx
import pytest

from app import railway_routing


@pytest.fixture
def worker(tmp_path, monkeypatch):
    storage = tmp_path / "campaign.sqlite3"
    with closing(sqlite3.connect(storage)) as db:
        db.executescript("""
            CREATE TABLE checkpoints (
                campaign TEXT PRIMARY KEY, case_key TEXT, received_at TEXT, next_eligible_at TEXT
            );
            INSERT INTO checkpoints VALUES
                ('agency', 'case-17', '2026-01-01T10:00:00Z', '2026-01-01T10:00:30Z');
        """)
    monkeypatch.setenv("PRODUCTION_ONLY_SECRET", "synthetic-production-only")
    identity = "UAD_DEPLOYMENT_TEST_RUNNER"
    token = "synthetic-qa-only-token"
    restarts, requests = [], []

    def deploy(*, target, storage_path, variables):
        restarts.append(target)
        assert storage_path == storage
        assert variables == {"UAD_DEPLOYMENT_ENVIRONMENT": "qa",
                             "UAD_WORKER_IDENTITY": identity, "UAD_WORKER_TOKEN": token}

    def protected_qa(request):
        requests.append(request)
        assert request.method == "POST"
        assert str(request.url) == (
            "https://dynamicontology.com/uad-qa/validation-cycles?customer_account_id=qa-client"
        )
        assert request.headers.get("authorization") == "Bearer " + token
        assert "cookie" not in request.headers
        assert b"synthetic-production-only" not in request.content
        return httpx.Response(201, json={"validation_cycle_id": "qa-result"})

    redeploy = getattr(railway_routing, "redeploy_test_worker", None)
    if not callable(redeploy):
        # Return to the test so a missing implementation is an assertion failure.
        return None, restarts, requests
    runtime = redeploy(
        actor="release-operator", authorized=True, storage_path=storage,
        identity=identity, qa_token=token, deploy=deploy, transport=httpx.MockTransport(protected_qa),
    )
    return runtime, restarts, requests


def test_redeploy_only_the_worker_and_recover_its_checkpoint(worker):
    runtime, restarts, requests = worker
    assert runtime is not None, "Missing independent Railway test worker deployment"
    assert restarts == ["worker"]
    assert runtime.checkpoint("agency") == {
        "case_key": "case-17", "received_at": "2026-01-01T10:00:00Z",
        "next_eligible_at": "2026-01-01T10:00:30Z",
    }
    assert not requests, "Restart must not resend the completed case"


def test_worker_submits_through_the_protected_qa_endpoint(worker):
    runtime, restarts, requests = worker
    assert runtime is not None, "Missing QA-only worker submission client"
    report = dict(customer_account_id="qa-client", package_name="case-18.xml",
                  xml_text="<SyntheticReport/>")
    result = runtime.submit(**report)
    request, = requests
    assert json.loads(request.content) == report
    assert result["validation_cycle_id"] == "qa-result"
    assert restarts == ["worker"]
