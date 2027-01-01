"""IT-100R11S10: estimate the remaining duration of a paced campaign.

Proposed read-only runner interface for the progress display:
    estimate_progress(run_id=..., now=..., initial_duration_seconds=...) -> {
        "total_cases": ...,
        "completed_cases": ...,
        "remaining_cases": ...,
        "estimated_remaining_seconds": ...,
    }

Use the supplied initial per-file estimate before any receipt is available.
Once durations are measured, use their arithmetic mean for remaining files.
Count only unfinished validation intervals and remaining inter-file waits.
The final receipt, not a subsequent delay, completes the campaign.

The nominal example is exactly 3 files of 8 seconds with n=2. A slower
second receipt is a control proving that progress uses measured durations.
No real overnight wait, live QA host or application database is involved.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import sqlite3

import httpx
import pytest

from app.railway_worker import CampaignWorker


ACCOUNT = "it100-r11s10-qa-account"
CAMPAIGN = "it100-r11s10-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
INITIAL_DURATION = 8.0
DELAY = 2.0
NAMES = ("first", "second", "third")


def _manifest(directory):
    cases = []
    for name in NAMES:
        xml = f"<MESSAGE><CASE>{name}</CASE></MESSAGE>".encode("utf-8")
        (directory / f"{name}.xml").write_bytes(xml)
        cases.append({
            "case_id": name,
            "status": "READY",
            "xml_path": f"{name}.xml",
            "xml_digest": sha256(xml).hexdigest(),
        })
    manifest = directory / "manifest.json"
    manifest.write_text(json.dumps({
        "revision": "it100-r11s10",
        "cases": cases,
    }), encoding="utf-8")
    return manifest


def _result(name):
    return {
        "cycle": {
            "customer_account_id": ACCOUNT,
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


def _snapshot(storage):
    # An estimate is a read operation, not another campaign advance.
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.iterdump())


def _durations(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        return dict(db.execute(
            "SELECT case_id, duration_seconds FROM campaign_receipts WHERE run_id=?",
            (CAMPAIGN,),
        ))


@pytest.mark.parametrize(
    "second_duration", [8.0, 12.0], ids=["nominal", "measured-duration"],
)
def test_estimate_progress_from_the_remaining_intervals(tmp_path, second_duration):
    manifest = _manifest(tmp_path)
    storage = (tmp_path / "worker.sqlite3").resolve()
    bearer = secrets.token_urlsafe(32)
    durations = {"first": 8.0, "second": second_duration, "third": 8.0}
    now = 0.0
    posts = []
    requests = []
    sent_at = {}

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + bearer
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]
        requests.append((now, request.method, route))

        if request.method == "POST":
            assert route == ENDPOINT
            payload = json.loads(request.content)
            name = payload["package_name"].removesuffix(".xml")
            key = request.headers.get("Idempotency-Key")
            assert name == NAMES[len(posts)] and name not in sent_at
            assert key and key not in {item[2] for item in posts}
            sent_at[name] = now
            posts.append((now, name, key))
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": f"cycle-{name}",
            })

        assert request.method == "GET" and not request.content
        assert route.startswith(ENDPOINT + "/cycle-")
        name = route.removeprefix(ENDPOINT + "/cycle-")
        assert name in sent_at
        if now < sent_at[name] + durations[name]:
            return httpx.Response(202)
        return httpx.Response(200, json=_result(name))

    transport = httpx.MockTransport(host)
    worker = CampaignWorker(storage, bearer, transport)
    worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

    def advance(instance, at):
        nonlocal now
        now = at
        return instance.advance_run(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=at,
        )

    def progress(instance, at, completed, remaining_seconds):
        estimate = getattr(instance, "estimate_progress", None)
        assert callable(estimate), (
            "IT-100R11S10: the runner must expose a read-only estimate of "
            "remaining validations and pacing intervals before the first dispatch."
        )
        before = _snapshot(storage)
        requests_before = list(requests)
        result = estimate(
            run_id=CAMPAIGN, now=at, initial_duration_seconds=INITIAL_DURATION,
        )
        assert result["total_cases"] == 3
        assert result["completed_cases"] == completed
        assert result["remaining_cases"] == 3 - completed
        assert result["estimated_remaining_seconds"] == remaining_seconds
        assert _snapshot(storage) == before, "Progress must not modify campaign state."
        assert requests == requests_before, "Progress must not contact the host."

    # Before dispatch: three validations and only two inter-file delays.
    progress(worker, 0.0, 0, 28.0)
    assert not posts

    advance(worker, 0.0)
    progress(worker, 0.0, 0, 28.0)

    first_received = 8.0
    state = advance(worker, first_received)
    assert state["received_at"] == first_received
    assert _durations(storage) == {"first": 8.0}

    # Two remaining validations, the wait just begun and one later wait.
    progress(worker, first_received, 1, 20.0)
    progress(worker, first_received + 1.0, 1, 19.0)
    second_sent = first_received + DELAY
    progress(worker, second_sent, 1, 18.0)
    assert [(at, name) for at, name, _ in posts] == [(0.0, "first")]

    advance(worker, second_sent)
    progress(worker, second_sent, 1, 18.0)
    second_received = second_sent + second_duration
    state = advance(worker, second_received)
    assert state["received_at"] == second_received
    assert _durations(storage) == {"first": 8.0, "second": second_duration}

    # The actual mean is 8 seconds in the nominal example and 10 in the
    # slower example. Exactly one validation and its preceding wait remain.
    measured_mean = (8.0 + second_duration) / 2
    progress(worker, second_received, 2, measured_mean + DELAY)
    progress(worker, second_received + 1.0, 2, measured_mean + 1.0)

    # Measurements are durable: an independent worker sees the same estimate.
    restarted = CampaignWorker(storage, bearer, transport)
    progress(restarted, second_received + 1.0, 2, measured_mean + 1.0)
    third_sent = second_received + DELAY
    progress(restarted, third_sent, 2, measured_mean)
    assert len(posts) == 2
    advance(restarted, third_sent)

    third_received = third_sent + durations["third"]
    state = advance(restarted, third_received)
    assert state["status"] == "COMPLETED"
    assert _durations(storage) == durations
    progress(restarted, third_received, 3, 0.0)
    progress(restarted, third_received + 10.0, 3, 0.0)
    assert [(at, name) for at, name, _ in posts] == [
        (0.0, "first"), (second_sent, "second"), (third_sent, "third"),
    ]
    if second_duration == 8.0:
        assert third_received == 28.0
