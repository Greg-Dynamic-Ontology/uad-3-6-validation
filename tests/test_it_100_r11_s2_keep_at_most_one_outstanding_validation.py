"""IT-100R11S2. Only the outstanding case's final result can start pacing."""
from hashlib import sha256
import json

import httpx
import pytest

from app.railway_worker import CampaignWorker


@pytest.mark.parametrize("event", ["acknowledgement", "pending-poll", "unrelated-final"])
def test_wait_for_correlated_final_result_before_starting_delay_or_next_file(tmp_path, event):
    cases = []
    for name in ("first", "second"):
        xml = f"<MESSAGE><ID>{name}</ID></MESSAGE>".encode()
        (tmp_path / f"{name}.xml").write_bytes(xml)
        cases.append({"case_id": name, "status": "READY", "xml_path": f"{name}.xml",
                      "xml_digest": sha256(xml).hexdigest()})
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"revision": "approved", "cases": cases}), encoding="utf-8")

    submissions, polls = [], []

    def host(request):
        if request.method == "POST":
            submissions.append(json.loads(request.content)["xml_text"])
            return httpx.Response(201, json={"customer_account_id": "qa-client",
                                             "validation_cycle_id": "cycle-1"})
        assert request.method == "GET"
        assert request.url.path == "/uad-qa/validation-cycles/cycle-1"
        polls.append(request.url)
        if event == "acknowledgement":
            return httpx.Response(202, json={"validation_cycle_id": "cycle-1"})
        detail = {"cycle": {"validation_cycle_id": "cycle-1", "current_validation_result_id": None},
                  "submissions": [], "current_result": None}
        if event == "unrelated-final":
            detail["cycle"]["current_validation_result_id"] = "other-result"
            detail["submissions"] = [{"validation_submission_id": "other", "package_name": "second.xml"}]
            detail["current_result"] = {
                "validation_result_id": "other-result", "validation_submission_id": "other",
                "validation_run": {"run_id": "other-run", "package_name": "second.xml",
                                   "data_validation_stage": "COMPLETED", "findings": []},
            }
        return httpx.Response(200, json=detail)

    worker = CampaignWorker(tmp_path / "worker.sqlite3", "synthetic-token", httpx.MockTransport(host))
    worker.start_run(run_id="campaign", manifest_path=manifest, delay_seconds=2.5)
    # Advance well past the delay without sleeping or supplying a matching final result.
    for now in (0, 1, 10):
        state = worker.advance_run(run_id="campaign", customer_account_id="qa-client", now=now)
        assert state["status"] == "WAITING"
        assert state["case_id"] == "first"
        assert state["received_at"] is None
        assert state["next_eligible_at"] is None
        assert submissions == ["<MESSAGE><ID>first</ID></MESSAGE>"]
    assert polls, "The worker must check the outstanding cycle for its final result"
