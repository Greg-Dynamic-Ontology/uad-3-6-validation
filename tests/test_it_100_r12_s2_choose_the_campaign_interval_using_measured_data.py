"""IT-100R12S2: review measured pilot timings and retain a scoped decision.

The approved pilot manifest declares its intended target before dispatch:
    "pilot": {
        "build": "...",
        "environment": "...",
        "measurement_origin": "RAILWAY_HOSTED",
    }

Proposed runner interface:
    pilot_report(run_id) includes build, environment, measurement_origin
    and statistics (count, minimum_seconds, maximum_seconds, mean_seconds,
    median_seconds, p95_seconds).
    choose_campaign_interval(run_id=..., build=..., environment=...,
                             file_count=..., delay_seconds=...) returns
    the saved decision, including its target, run_id, statistics,
    file_count, chosen_delay_seconds and estimated_campaign_seconds.
    pilot_history(build=..., environment=...) returns saved decisions.

Use the empirical nearest-rank 95th percentile, rank ceil(0.95 * count).
All host responses, provenance labels and clock values are synthetic.
No live Railway deployment or workstation benchmark is performed.
"""
from hashlib import sha256
import json

import httpx
import pytest

from app.railway_worker import CampaignWorker


ACCOUNT = "it100-r12s2-qa-account"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
BUILD = "candidate-build-a"
OTHER_BUILD = "candidate-build-b"
ENVIRONMENT = "qa"
OTHER_ENVIRONMENT = "qa-preview"
HOSTED = "RAILWAY_HOSTED"
PILOT_DELAY = 3.5
BEARER = "synthetic-pilot-runner-token"


def _manifest(root, run_id, build, environment, origin):
    directory = root / run_id
    directory.mkdir()
    cases = []
    for agency in ("fannie-mae", "freddie-mac"):
        for number in range(12):
            relative = f"sample-{number}/report.xml"
            original = directory / agency / relative
            original.parent.mkdir(parents=True, exist_ok=True)
            content = f"<MESSAGE><REPORT>{number}</REPORT></MESSAGE>".encode()
            original.write_bytes(content)
            digest = sha256(content).hexdigest()
            identity = sha256(
                "\0".join((agency, relative, "v1", digest)).encode(),
            ).hexdigest()
            cases.append({
                "case_id": identity,
                "source_id": identity,
                "agency": agency,
                "status": "READY",
                "xml_path": original.relative_to(directory).as_posix(),
                "xml_digest": digest,
            })
    path = directory / "manifest.json"
    path.write_text(json.dumps({
        "revision": f"approved-pilot-{run_id}",
        "pilot": {
            "build": build,
            "environment": environment,
            "measurement_origin": origin,
        },
        "cases": cases,
    }), encoding="utf-8")
    return path, cases


def _run_pilot(root, storage, run_id, build, environment, durations, origin=HOSTED):
    manifest, cases = _manifest(root, run_id, build, environment, origin)
    assert len(cases) == len(durations) == 24
    posts = []
    delivered = []
    now = 100.0
    sent_at = now

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + BEARER
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]
        if request.method == "POST":
            index = len(posts)
            assert route == ENDPOINT and index == len(delivered)
            assert index < len(cases)
            payload = json.loads(request.content)
            assert sha256(payload["xml_text"].encode()).hexdigest() == cases[index]["xml_digest"]
            key = request.headers.get("Idempotency-Key")
            assert key and key not in posts
            posts.append(key)
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": f"{run_id}-cycle-{index}",
            })
        index = len(posts) - 1
        cycle = f"{run_id}-cycle-{index}"
        assert request.method == "GET" and route == f"{ENDPOINT}/{cycle}"
        if now < sent_at + durations[index]:
            return httpx.Response(202)
        delivered.append(index)
        return httpx.Response(200, json={
            "cycle": {
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": cycle,
                "current_validation_result_id": f"result-{index}",
            },
            "submissions": [{
                "validation_submission_id": f"submission-{index}",
                "package_name": "report.xml",
            }],
            "current_result": {
                "validation_result_id": f"result-{index}",
                "validation_submission_id": f"submission-{index}",
                "validation_run": {
                    "run_id": f"host-{run_id}-{index}",
                    "package_name": "report.xml",
                    "data_validation_stage": "COMPLETED",
                    "findings": [],
                },
            },
        })

    worker = CampaignWorker(storage, BEARER, httpx.MockTransport(host))
    worker.start_run(run_id=run_id, manifest_path=manifest, delay_seconds=PILOT_DELAY)
    for index, duration in enumerate(durations):
        now = sent_at
        state = worker.advance_run(run_id=run_id, customer_account_id=ACCOUNT, now=now)
        assert state["case_id"] == cases[index]["case_id"]
        now = sent_at + duration
        state = worker.advance_run(run_id=run_id, customer_account_id=ACCOUNT, now=now)
        assert state["received_at"] == now
        sent_at = now + PILOT_DELAY

    assert state["status"] == "COMPLETED"
    assert len(posts) == len(delivered) == 24
    report = worker.pilot_report(run_id)
    assert report["status"] == "COMPLETE" and not report["missing_case_ids"]
    assert [row["duration_seconds"] for row in report["measurements"]] == durations
    return manifest


def test_choose_the_campaign_interval_using_measured_data(tmp_path):
    storage = (tmp_path / "worker.sqlite3").resolve()
    # Deliberate outlier: mean, median, maximum and p95 are distinct.
    durations = [float(n) for n in range(1, 24)] + [36.0]
    _run_pilot(tmp_path, storage, "first-pilot", BUILD, ENVIRONMENT, durations)

    def forbidden_network(request):
        raise AssertionError("Review and interval selection must not contact the host.")

    transport = httpx.MockTransport(forbidden_network)
    reviewer = CampaignWorker(storage, BEARER, transport)
    report = reviewer.pilot_report("first-pilot")
    stats = {
        "count": 24,
        "minimum_seconds": 1.0,
        "maximum_seconds": 36.0,
        "mean_seconds": 13.0,
        "median_seconds": 12.5,
        "p95_seconds": 23.0,
    }
    assert report.get("statistics") == stats, (
        "IT-100R12S2: review must show measured count, minimum, maximum, "
        "mean, median and empirical 95th percentile."
    )
    assert report["build"] == BUILD
    assert report["environment"] == ENVIRONMENT
    assert report["measurement_origin"] == HOSTED

    choose = getattr(reviewer, "choose_campaign_interval", None)
    history = getattr(reviewer, "pilot_history", None)
    assert callable(choose) and callable(history), (
        "IT-100R12S2: retain the chosen interval and pilot history by build and environment."
    )

    def selection(instance, run_id, build, environment, count, delay):
        return instance.choose_campaign_interval(
            run_id=run_id, build=build, environment=environment,
            file_count=count, delay_seconds=delay,
        )

    # A pilot cannot be attributed to some other build or environment.
    with pytest.raises(ValueError):
        selection(reviewer, "first-pilot", OTHER_BUILD, ENVIRONMENT, 100, 2.5)
    with pytest.raises(ValueError):
        selection(reviewer, "first-pilot", BUILD, OTHER_ENVIRONMENT, 100, 2.5)

    chosen = selection(reviewer, "first-pilot", BUILD, ENVIRONMENT, 100, 2.5)
    assert chosen["run_id"] == "first-pilot"
    assert chosen["build"] == BUILD and chosen["environment"] == ENVIRONMENT
    assert chosen["statistics"] == stats
    assert chosen["file_count"] == 100
    assert chosen["chosen_delay_seconds"] == 2.5
    # 100 * 13 + 99 * 2.5. The pilot's original 3.5-second delay is not used.
    assert chosen["estimated_campaign_seconds"] == 1547.5
    assert reviewer.run_configuration("first-pilot")["delay_seconds"] == PILOT_DELAY

    # Retain prior decisions when reviewing another complete hosted pilot.
    _run_pilot(tmp_path, storage, "second-pilot", BUILD, ENVIRONMENT, [4.0] * 24)
    newer = selection(reviewer, "second-pilot", BUILD, ENVIRONMENT, 1, 10.0)
    assert newer["statistics"]["mean_seconds"] == 4.0
    assert newer["chosen_delay_seconds"] == 10.0
    assert newer["estimated_campaign_seconds"] == 4.0  # One file, zero waits.

    # Both build and environment participate in history isolation.
    _run_pilot(tmp_path, storage, "other-build", OTHER_BUILD, ENVIRONMENT, [6.0] * 24)
    other_build = selection(reviewer, "other-build", OTHER_BUILD, ENVIRONMENT, 10, 1.0)
    _run_pilot(tmp_path, storage, "other-environment", BUILD, OTHER_ENVIRONMENT, [9.0] * 24)
    other_environment = selection(
        reviewer, "other-environment", BUILD, OTHER_ENVIRONMENT, 10, 1.0,
    )

    # Adversarial provenance control: even a complete set of plausible,
    # fast timings declared to be workstation measurements cannot authorize
    # a hosted delay decision. The receipts themselves are synthetic.
    _run_pilot(
        tmp_path, storage, "workstation-control", BUILD, ENVIRONMENT,
        [0.25] * 24, origin="WORKSTATION",
    )
    with pytest.raises(ValueError):
        selection(reviewer, "workstation-control", BUILD, ENVIRONMENT, 100, 0.0)

    # Reopen the durable history without relying on any process-local data.
    restarted = CampaignWorker(storage, BEARER, transport)
    records = restarted.pilot_history(build=BUILD, environment=ENVIRONMENT)
    assert len(records) == 2
    assert {record["run_id"]: record for record in records} == {
        "first-pilot": chosen,
        "second-pilot": newer,
    }
    assert restarted.pilot_history(build=OTHER_BUILD, environment=ENVIRONMENT) == [other_build]
    assert restarted.pilot_history(build=BUILD, environment=OTHER_ENVIRONMENT) == [other_environment]
    assert restarted.pilot_history(build=OTHER_BUILD, environment=OTHER_ENVIRONMENT) == []
