"""IT-100R12S1: benchmark all 24 approved agency originals.

The pilot manifest represents an approved selection of the 24 original
agency identities (12 per agency), not generated variants. Use synthetic
XML, a fake timeline and HTTPX MockTransport; no deployed campaign is run.

Proposed read-only worker interface:
    pilot_report(run_id) -> {
        "status": "COMPLETE" or "INCOMPLETE",
        "measurements": [
            {"case_id": ..., "dispatched_at": ..., "received_at": ...,
             "duration_seconds": ...}, ...
        ],
        "missing_case_ids": [...]
    }

Each pilot case ID is its approved source identity. A duration is measured
from submission dispatch to receipt of the correlated completed result.
An outstanding or unstarted case has no measured duration.
"""
from hashlib import sha256
import json
import secrets

import httpx
import pytest

from app.railway_worker import CampaignWorker


RUN_ID = "it100-r12s1-pilot"
ACCOUNT = "it100-r12s1-qa-account"
QA_ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
DELAY = 3.5


def _approved_pilot_manifest(directory):
    cases = []
    for agency in ("fannie-mae", "freddie-mac"):
        for number in range(12):
            relative = f"Appendix D-1 Sample {number}/report.xml"
            content = f'<MESSAGE><REPORT id="{number}"/></MESSAGE>'.encode("utf-8")
            digest = sha256(content).hexdigest()
            version = "v1"
            source_id = sha256(
                "\0".join((agency, relative, version, digest)).encode("utf-8")
            ).hexdigest()

            original = directory / agency / relative
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_bytes(content)
            cases.append({
                "case_id": source_id,
                "source_id": source_id,
                "agency": agency,
                "relative_path": relative,
                "version": version,
                "status": "READY",
                "xml_path": original.relative_to(directory).as_posix(),
                "xml_digest": digest,
            })

    assert len(cases) == 24
    assert len({case["case_id"] for case in cases}) == 24
    # Matching XML bytes across agencies must not collapse source identities.
    assert len({case["xml_digest"] for case in cases}) == 12
    manifest = directory / "pilot-manifest.json"
    manifest.write_text(
        json.dumps({"revision": "approved-originals-pilot", "cases": cases}),
        encoding="utf-8",
    )
    return manifest, cases


def _final_result(cycle_id, package_name, index):
    return {
        "cycle": {
            "customer_account_id": ACCOUNT,
            "validation_cycle_id": cycle_id,
            "current_validation_result_id": f"result-{index}",
        },
        "submissions": [{
            "validation_submission_id": f"submission-{index}",
            "package_name": package_name,
        }],
        "current_result": {
            "validation_result_id": f"result-{index}",
            "validation_submission_id": f"submission-{index}",
            "validation_run": {
                "run_id": f"host-run-{index}",
                "package_name": package_name,
                "data_validation_stage": "COMPLETED",
                "findings": [],
            },
        },
    }


@pytest.mark.parametrize("completed_count", [24, 7], ids=["complete", "incomplete"])
def test_benchmark_the_hosted_qa_build(tmp_path, completed_count):
    manifest, cases = _approved_pilot_manifest(tmp_path)
    storage = tmp_path / "worker.sqlite3"
    bearer = secrets.token_urlsafe(32)
    expected = {}
    timeline = []
    dispatch_at = 20.0

    for index, case in enumerate(cases):
        # Separate synthetic upload, server processing and delivery intervals.
        # All values are exact binary fractions; no real clock or sleep.
        upload_seconds = 0.5 + 0.25 * (index % 3)
        processing_seconds = 1.0 + 0.5 * (index % 4)
        delivery_seconds = 0.25 + 0.5 * (index % 2)
        upload_finished_at = dispatch_at + upload_seconds
        server_completed_at = upload_finished_at + processing_seconds
        received_at = server_completed_at + delivery_seconds
        timeline.append((dispatch_at, upload_finished_at, server_completed_at, received_at))
        expected[case["case_id"]] = {
            "case_id": case["case_id"],
            "dispatched_at": dispatch_at,
            "received_at": received_at,
            "duration_seconds": upload_seconds + processing_seconds + delivery_seconds,
        }
        dispatch_at = received_at + DELAY

    posts = []
    delivered = []
    now = 0.0

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + bearer
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]

        if request.method == "POST":
            assert route == QA_ENDPOINT
            index = len(posts)
            assert index < 24, "Each approved original may be submitted only once."
            case = cases[index]
            assert now == timeline[index][0], "Use the sequential post-receipt delay."
            assert index == len(delivered), "No overlap between outstanding originals."
            content = (tmp_path / case["xml_path"]).read_bytes()
            payload = json.loads(request.content)
            assert payload == {
                "customer_account_id": ACCOUNT,
                "package_name": "report.xml",
                "xml_text": content.decode("utf-8"),
            }
            assert sha256(content).hexdigest() == case["xml_digest"]
            key = request.headers.get("Idempotency-Key")
            assert key and key not in {item[1] for item in posts}
            posts.append((case["case_id"], key))
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": f"cycle-{index}",
            })

        assert request.method == "GET"
        index = len(posts) - 1
        assert route == f"{QA_ENDPOINT}/cycle-{index}"

        # Even at server completion the result has not reached the runner.
        # The host exposes the final result only at its delivery instant.
        if index >= completed_count or now < timeline[index][3]:
            return httpx.Response(202)
        assert now == timeline[index][3]
        assert index == len(delivered), "Do not record a result more than once."
        delivered.append(cases[index]["case_id"])
        return httpx.Response(200, json=_final_result(f"cycle-{index}", "report.xml", index))

    transport = httpx.MockTransport(host)
    worker = CampaignWorker(storage, bearer, transport)
    worker.start_run(run_id=RUN_ID, manifest_path=manifest, delay_seconds=DELAY)

    def advance(instance, at):
        nonlocal now
        now = at
        return instance.advance_run(run_id=RUN_ID, customer_account_id=ACCOUNT, now=at)

    for index in range(completed_count):
        dispatch, uploaded, server_completed, received = timeline[index]
        state = advance(worker, dispatch)
        assert state["case_id"] == cases[index]["case_id"]
        assert len(posts) == index + 1

        for instant in (uploaded, server_completed):
            state = advance(worker, instant)
            assert state["received_at"] is None
            assert state["next_eligible_at"] is None
            assert len(delivered) == index

        state = advance(worker, received)
        assert state["received_at"] == received
        assert state["next_eligible_at"] == received + DELAY

        advance(worker, received + DELAY - 0.25)
        assert len(posts) == index + 1

    if completed_count < 24:
        # One more original was submitted but has no verified result; the
        # remaining originals were never submitted. Neither has a duration.
        dispatch, uploaded, server_completed, received = timeline[completed_count]
        advance(worker, dispatch)
        advance(worker, received)
        assert len(posts) == completed_count + 1
    else:
        # Advancing beyond the final delay must not repeat a completed source.
        advance(worker, timeline[-1][3] + DELAY)
        assert len(posts) == 24

    assert delivered == [case["case_id"] for case in cases[:completed_count]]
    assert len({case_id for case_id, _ in posts}) == len(posts)

    # A fresh worker must report the persisted measurements without a new
    # submission, lookup, timing estimate, or in-memory pilot history.
    def forbidden_network(request):
        raise AssertionError("Reading pilot evidence must not call the host.")

    restarted = CampaignWorker(storage, bearer, httpx.MockTransport(forbidden_network))
    report_pilot = getattr(restarted, "pilot_report", None)
    assert callable(report_pilot), (
        "IT-100R12S1: the worker must expose durable per-original pilot measurements."
    )
    report = report_pilot(RUN_ID)
    assert report["status"] == ("COMPLETE" if completed_count == 24 else "INCOMPLETE")
    measurements = report["measurements"]
    assert len(measurements) == completed_count
    assert len({row["case_id"] for row in measurements}) == completed_count
    measured = {row["case_id"]: row for row in measurements}

    for case in cases[:completed_count]:
        case_id = case["case_id"]
        assert case_id in measured
        for field, value in expected[case_id].items():
            assert measured[case_id][field] == value, (
                "IT-100R12S1: measure dispatch through correlated result "
                "receipt, including delivery but excluding pacing delay."
            )

    missing = {case["case_id"] for case in cases[completed_count:]}
    assert set(report["missing_case_ids"]) == missing
    assert not missing.intersection(measured), "Never invent a missing duration."
