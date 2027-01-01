"""IT-100R11S5. Resume durable pacing or reconcile an uncertain submission."""
from hashlib import sha256
import json

import httpx
import pytest

from app.railway_worker import CampaignWorker


def make_manifest(tmp_path):
    cases = []
    for name in ("first", "second"):
        xml = f"<MESSAGE><ID>{name}</ID></MESSAGE>".encode()
        (tmp_path / f"{name}.xml").write_bytes(xml)
        cases.append({
            "case_id": name,
            "status": "READY",
            "xml_path": f"{name}.xml",
            "xml_digest": sha256(xml).hexdigest(),
        })
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"revision": "approved", "cases": cases}),
        encoding="utf-8",
    )
    return manifest


def final_result(name):
    return {
        "cycle": {
            "validation_cycle_id": f"cycle-{name}",
            "current_validation_result_id": f"result-{name}",
        },
        "submissions": [{
            "validation_submission_id": f"submission-{name}",
            "package_name": f"{name}.xml",
        }],
        "current_result": {
            "validation_result_id": f"result-{name}",
            "validation_submission_id": f"submission-{name}",
            "validation_run": {
                "run_id": f"host-run-{name}",
                "package_name": f"{name}.xml",
                "data_validation_stage": "COMPLETED",
                "findings": [],
            },
        },
    }


def test_restart_skips_completed_case_and_honors_remaining_delay(tmp_path):
    manifest = make_manifest(tmp_path)
    storage = tmp_path / "worker.sqlite3"
    submissions = []

    def host(request):
        if request.method == "POST":
            name = json.loads(request.content)["package_name"]
            submissions.append(name)
            return httpx.Response(201, json={
                "customer_account_id": "qa-client",
                "validation_cycle_id": f"cycle-{name.removesuffix('.xml')}",
            })
        assert request.method == "GET"
        if request.url.path.endswith("/cycle-second"):
            return httpx.Response(202)
        assert request.url.path.endswith("/cycle-first")
        return httpx.Response(200, json=final_result("first"))

    transport = httpx.MockTransport(host)
    worker = CampaignWorker(storage, "synthetic-token", transport)
    worker.start_run(run_id="campaign", manifest_path=manifest, delay_seconds=2.5)
    worker.advance_run(run_id="campaign", customer_account_id="qa-client", now=0)
    worker.advance_run(run_id="campaign", customer_account_id="qa-client", now=8)
    checkpoint = worker.checkpoint("campaign")
    assert checkpoint is not None
    assert checkpoint["case_key"] == "first"
    assert float(checkpoint["received_at"]) == 8
    assert float(checkpoint["next_eligible_at"]) == 10.5

    # A fresh worker instance has only the existing durable storage.
    restarted = CampaignWorker(storage, "synthetic-token", transport)
    assert restarted.checkpoint("campaign") == checkpoint

    for now in (9, 10.49):
        restarted.advance_run(run_id="campaign", customer_account_id="qa-client", now=now)
        assert submissions == ["first.xml"]
        assert restarted.checkpoint("campaign") == checkpoint

    for now in (10.5, 10.5, 20):
        restarted.advance_run(run_id="campaign", customer_account_id="qa-client", now=now)
    assert submissions == ["first.xml", "second.xml"]


@pytest.mark.parametrize("outcome", ["found", "uncertain"])
def test_reconcile_in_flight_request_by_stable_key_before_continuing(tmp_path, outcome):
    manifest = make_manifest(tmp_path)
    storage = tmp_path / "worker.sqlite3"
    submissions = []
    lookups = []
    polls = []

    def host(request):
        assert request.url.params["customer_account_id"] == "qa-client"
        if request.method == "POST":
            name = json.loads(request.content)["package_name"]
            key = request.headers.get("Idempotency-Key")
            submissions.append((name, key))
            if name == "first.xml":
                # The host accepted the request; its response never reached the worker.
                raise httpx.ReadTimeout("Synthetic lost receipt", request=request)
            assert name == "second.xml"
            return httpx.Response(201, json={
                "customer_account_id": "qa-client",
                "validation_cycle_id": "cycle-second",
            })
        assert request.method == "GET"
        polls.append(request.url.path)
        assert request.url.path.endswith("/cycle-first")
        assert outcome == "found"
        return httpx.Response(200, json=final_result("first"))

    transport = httpx.MockTransport(host)
    worker = CampaignWorker(storage, "synthetic-token", transport)
    worker.start_run(run_id="campaign", manifest_path=manifest, delay_seconds=2.5)
    worker.advance_run(run_id="campaign", customer_account_id="qa-client", now=0)

    assert len(submissions) == 1
    name, request_key = submissions[0]
    assert name == "first.xml"
    assert request_key and request_key.strip(), "Submission requires a stable request key"
    assert worker.checkpoint("campaign") is None

    # Proposed read-only reconciliation dependency for the worker unit test.
    # It never resubmits XML or creates a new validation.
    def reconcile_request(*, customer_account_id, request_key):
        lookups.append((customer_account_id, request_key))
        if outcome == "uncertain":
            return None
        return {
            "customer_account_id": customer_account_id,
            "request_key": request_key,
            "validation_cycle_id": "cycle-first",
        }

    restarted = CampaignWorker(
        storage, "synthetic-token", transport,
        reconcile_request=reconcile_request,
    )
    state = restarted.advance_run(
        run_id="campaign", customer_account_id="qa-client", now=8,
    )
    assert lookups and all(item == ("qa-client", request_key) for item in lookups)
    assert submissions == [("first.xml", request_key)]

    if outcome == "uncertain":
        assert state["status"] == "PAUSED"
        assert state["received_at"] is None
        assert state["next_eligible_at"] is None
        restarted.advance_run(run_id="campaign", customer_account_id="qa-client", now=100)
        assert submissions == [("first.xml", request_key)]
        assert not polls
        assert restarted.checkpoint("campaign") is None
        return

    # Recovery may find the cycle and poll it in separate advances.
    state = restarted.advance_run(
        run_id="campaign", customer_account_id="qa-client", now=8,
    )
    assert polls
    assert all(item == ("qa-client", request_key) for item in lookups)
    assert state["received_at"] == 8
    assert state["next_eligible_at"] == 10.5
    assert restarted.checkpoint("campaign")["case_key"] == "first"

    restarted.advance_run(run_id="campaign", customer_account_id="qa-client", now=10.49)
    assert submissions == [("first.xml", request_key)]
    restarted.advance_run(run_id="campaign", customer_account_id="qa-client", now=10.5)
    assert len(submissions) == 2
    assert submissions[1][0] == "second.xml"
    assert submissions[1][1] and submissions[1][1] != request_key
