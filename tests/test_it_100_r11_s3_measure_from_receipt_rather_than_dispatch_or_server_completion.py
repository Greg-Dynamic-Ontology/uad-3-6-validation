"""IT-100R11S3. Pace successive validations from receipt of the final result."""
from hashlib import sha256
import json

import httpx
import pytest

from app.railway_worker import CampaignWorker


@pytest.mark.parametrize(
    ("delay", "earliest"),
    [(0, 8), (1, 9), (2.5, 10.5), (10, 18)],
)
def test_measure_from_receipt_rather_than_dispatch_or_server_completion(
    tmp_path, delay, earliest
):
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

    now = 0
    host_completed_at = 6
    result_received_at = 8
    submissions = []

    def host(request):
        assert request.url.params["customer_account_id"] == "qa-client"

        if request.method == "POST":
            payload = json.loads(request.content)
            package = payload["package_name"]
            if package == "first.xml":
                cycle_id = "cycle-1"
            else:
                assert package == "second.xml"
                # Read the persisted checkpoint through an independent connection
                # before the successor submission is accepted.
                checkpoint = worker.checkpoint("campaign")
                assert checkpoint is not None
                assert checkpoint["case_key"] == "first"
                assert checkpoint["received_at"] is not None
                assert checkpoint["next_eligible_at"] is not None
                cycle_id = "cycle-2"

            submissions.append((now, package))
            return httpx.Response(201, json={
                "customer_account_id": "qa-client",
                "validation_cycle_id": cycle_id,
            })

        assert request.method == "GET"
        if request.url.path == "/uad-qa/validation-cycles/cycle-2":
            return httpx.Response(202, json={"validation_cycle_id": "cycle-2"})
        assert request.url.path == "/uad-qa/validation-cycles/cycle-1"

        # The host completes at second 6, but its final result is not visible
        # to the runner until second 8.
        if now < result_received_at:
            return httpx.Response(202, json={"validation_cycle_id": "cycle-1"})
        assert now >= host_completed_at
        return httpx.Response(200, json={
            "cycle": {
                "validation_cycle_id": "cycle-1",
                "current_validation_result_id": "result-1",
            },
            "submissions": [{
                "validation_submission_id": "submission-1",
                "package_name": "first.xml",
            }],
            "current_result": {
                "validation_result_id": "result-1",
                "validation_submission_id": "submission-1",
                "validation_run": {
                    "run_id": "host-run-1",
                    "package_name": "first.xml",
                    "data_validation_stage": "COMPLETED",
                    "created_at": "1970-01-01T00:00:06Z",
                    "findings": [],
                },
            },
        })

    worker = CampaignWorker(
        tmp_path / "worker.sqlite3",
        "synthetic-token",
        httpx.MockTransport(host),
    )
    worker.start_run(run_id="campaign", manifest_path=manifest, delay_seconds=delay)

    def advance(instant):
        nonlocal now
        now = instant
        return worker.advance_run(
            run_id="campaign", customer_account_id="qa-client", now=now
        )

    advance(0)
    assert submissions == [(0, "first.xml")]

    for instant in (host_completed_at, result_received_at - 0.001):
        state = advance(instant)
        assert state["received_at"] is None
        assert state["next_eligible_at"] is None
        assert submissions == [(0, "first.xml")]

    state = advance(result_received_at)
    if delay > 0:
        assert state["received_at"] == result_received_at
        assert state["next_eligible_at"] == earliest
        assert submissions == [(0, "first.xml")]

        advance(earliest - 0.001)
        assert submissions == [(0, "first.xml")]

    # Zero delay may dispatch at receipt or on the next call at the same instant.
    advance(earliest)
    assert submissions == [(0, "first.xml"), (earliest, "second.xml")]

    # Repeated advancement must not submit the same file again.
    advance(earliest)
    advance(earliest + 100)
    assert submissions == [(0, "first.xml"), (earliest, "second.xml")]