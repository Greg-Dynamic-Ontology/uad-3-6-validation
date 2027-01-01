"""IT-100R11S4. Pause and resume without resetting the pacing deadline."""
from hashlib import sha256
import json

import httpx
import pytest

from app.railway_worker import CampaignWorker


@pytest.mark.parametrize("resume_at", [9, 40], ids=["before-deadline", "after-deadline"])
def test_pause_during_a_delay(tmp_path, resume_at):
    delay = 2.5
    received_at = 8
    deadline = received_at + delay

    cases = []
    for name in ("first", "second", "third"):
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
    submissions = []

    def host(request):
        assert request.url.params["customer_account_id"] == "qa-client"
        if request.method == "POST":
            package = json.loads(request.content)["package_name"]
            name = package.removesuffix(".xml")
            submissions.append((now, name))
            return httpx.Response(201, json={
                "customer_account_id": "qa-client",
                "validation_cycle_id": f"cycle-{name}",
            })

        assert request.method == "GET"
        name = request.url.path.rsplit("/", 1)[-1].removeprefix("cycle-")
        assert name in [case for _, case in submissions]
        if name == "first" and now < received_at:
            return httpx.Response(202)
        if name == "third":
            return httpx.Response(202)
        return httpx.Response(200, json={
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
    state = advance(received_at)
    assert state["received_at"] == received_at
    assert state["next_eligible_at"] == deadline
    assert submissions == [(0, "first")]
    checkpoint = worker.checkpoint("campaign")
    assert checkpoint is not None
    assert checkpoint["case_key"] == "first"

    # Pause after receipt, but before the original deadline.
    advance(8.5)
    pause = getattr(worker, "pause_run", None)
    resume = getattr(worker, "resume_run", None)
    assert callable(pause), "The campaign worker must support operator pause"
    assert callable(resume), "The campaign worker must support operator resume"
    pause(run_id="campaign")

    # Even an expired delay cannot permit dispatch while paused.
    advance(resume_at - 0.25)
    assert submissions == [(0, "first")]
    assert worker.checkpoint("campaign") == checkpoint

    now = resume_at
    resume(run_id="campaign")
    eligible = max(resume_at, deadline)
    if resume_at < deadline:
        advance(resume_at)
        advance(deadline - 0.25)
        assert submissions == [(0, "first")]
        assert worker.checkpoint("campaign") == checkpoint

    advance(eligible)
    assert submissions == [(0, "first"), (eligible, "second")]

    # The second case completes at the same instant. Elapsed intervals
    # during the pause must not cause the third case to be sent in a burst.
    state = advance(eligible)
    assert state["received_at"] == eligible
    assert state["next_eligible_at"] == eligible + delay
    advance(eligible + delay - 0.25)
    assert submissions == [(0, "first"), (eligible, "second")]

    advance(eligible + delay)
    advance(eligible + delay)
    assert submissions == [
        (0, "first"),
        (eligible, "second"),
        (eligible + delay, "third"),
    ]
