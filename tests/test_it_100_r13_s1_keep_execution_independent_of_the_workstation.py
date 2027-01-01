"""IT-100R13S1: continue the campaign in the independent worker runtime.

The Given is a provisioned worker-owned volume and versioned fixture
library. Simulate shutdown by deleting the separate, disposable
workstation directory and discarding its initiating worker object.

Proposed worker runtime entry point:
    run_campaign(run_id=..., customer_account_id=...,
                 clock=..., sleep=..., poll_interval_seconds=...)

The service loop owns subsequent advances. Inject a synthetic clock and
sleep function so it can finish deterministically without a workstation,
real waits, a browser, an interactive login, or a live Railway deployment.
"""
from contextlib import closing
from hashlib import sha256
import builtins
import json
import math
import shutil
import sqlite3
import webbrowser

import httpx

from app.railway_worker import CampaignWorker


ACCOUNT = "it100-r13s1-qa-account"
CAMPAIGN = "it100-r13s1-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
TOKEN = "synthetic-qa-worker-service-token"
REVISION = "approved-fixture-library-r17"
DELAY = 2.5
DURATION = 8.0
NAMES = ("first", "second", "third")


def _fixture_library(directory):
    directory.mkdir(parents=True)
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
        "revision": REVISION,
        "cases": cases,
    }), encoding="utf-8")
    return manifest


def _final_result(name):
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


def _receipts(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            row["case_id"]: dict(row)
            for row in db.execute(
                "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
            )
        }


def test_keep_execution_independent_of_the_workstation(tmp_path, monkeypatch):
    workstation = tmp_path / "workstation"
    original = _fixture_library(workstation / REVISION)
    worker_root = tmp_path / "railway-worker"
    worker_library = worker_root / "fixtures" / REVISION
    worker_library.parent.mkdir(parents=True)
    # Given the versioned library has already been provisioned on Railway.
    # This test is not testing a workstation-to-host deployment mechanism.
    shutil.copytree(original.parent, worker_library)
    manifest = worker_library / "manifest.json"
    storage = (worker_root / "worker.sqlite3").resolve()

    now = 100.0
    posts = []
    receipt_times = {}
    sleeps = []
    clock_reads = 0
    sent_at = {}

    def host(request):
        # The independent worker uses its assigned QA service credential.
        # No browser session, cookie, or interactive authentication is used.
        assert request.headers.get("Authorization") == "Bearer " + TOKEN
        assert "cookie" not in request.headers
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]
        if request.method == "POST":
            assert route == ENDPOINT
            data = json.loads(request.content)
            name = data["package_name"].removesuffix(".xml")
            assert len(posts) < len(NAMES) and name == NAMES[len(posts)]
            assert name not in sent_at
            assert data["xml_text"] == (worker_library / f"{name}.xml").read_text(
                encoding="utf-8",
            )
            key = request.headers.get("Idempotency-Key")
            assert key and key not in {item[2] for item in posts}
            if posts:
                previous = posts[-1][1]
                assert previous in receipt_times
                assert now >= receipt_times[previous] + DELAY
                assert previous in _receipts(storage)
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
        if now < sent_at[name] + DURATION:
            return httpx.Response(202)
        assert name not in receipt_times, "Do not receive a completed case twice."
        receipt_times[name] = now
        return httpx.Response(200, json=_final_result(name))

    def forbidden(*args, **kwargs):
        raise AssertionError("Worker execution must not require a browser or interactive login.")

    def forbidden_live_network(*args, **kwargs):
        raise AssertionError("Only the synthetic QA service transport is permitted.")

    monkeypatch.setattr(builtins, "input", forbidden)
    monkeypatch.setattr(webbrowser, "open", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden_live_network)

    transport = httpx.MockTransport(host)
    initiator = CampaignWorker(storage, TOKEN, transport)
    initiator.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)
    initiator.advance_run(run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=now)
    now = 108.0
    state = initiator.advance_run(
        run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=now,
    )
    assert state["received_at"] == 108.0
    assert initiator.checkpoint(CAMPAIGN) == {
        "case_key": "first", "received_at": 108.0, "next_eligible_at": 110.5,
    }
    first = _receipts(storage)["first"]

    # Workstation shutdown occurs during the first post-receipt delay.
    # Only the already provisioned worker files and checkpoints survive.
    now = 109.0
    del initiator
    shutil.rmtree(workstation)
    assert not workstation.exists()
    assert manifest.is_file() and storage.is_file()
    runtime = CampaignWorker(storage, TOKEN, transport)
    config = runtime.run_configuration(CAMPAIGN)
    assert config["revision"] == REVISION
    assert config["manifest_path"] == str(manifest.resolve())

    def clock():
        nonlocal clock_reads
        clock_reads += 1
        assert clock_reads <= 250, "The independent service must not busy-loop."
        return now

    def sleep(seconds):
        nonlocal now
        assert isinstance(seconds, (int, float)) and math.isfinite(seconds) and seconds > 0
        assert len(sleeps) < 100, "The independent service must make bounded progress."
        sleeps.append(seconds)
        now += seconds
        assert now <= 160.0, "No unbounded wait or stall in the healthy campaign."

    run_campaign = getattr(runtime, "run_campaign", None)
    assert callable(run_campaign), (
        "IT-100R13S1: the Railway worker must own an autonomous campaign "
        "execution loop after the initiating workstation is unavailable."
    )
    # No more operator-side advance_run calls: the worker runs the campaign.
    final = run_campaign(
        run_id=CAMPAIGN, customer_account_id=ACCOUNT,
        clock=clock, sleep=sleep, poll_interval_seconds=0.5,
    )
    assert final["status"] == "COMPLETED"
    assert final["case_id"] == "third"
    assert final["received_at"] == now == 129.0
    assert sleeps
    assert [(at, name) for at, name, _ in posts] == [
        (100.0, "first"), (110.5, "second"), (121.0, "third"),
    ]
    assert receipt_times == {"first": 108.0, "second": 118.5, "third": 129.0}

    # A new reader sees all receipts on durable worker storage, including
    # the original checkpoint unchanged, without making network requests.
    reader = CampaignWorker(storage, TOKEN, httpx.MockTransport(forbidden_live_network))
    rows = _receipts(storage)
    assert set(rows) == set(NAMES)
    assert rows["first"] == first
    for name in NAMES:
        assert rows[name]["duration_seconds"] == DURATION
        assert rows[name]["received_at"] == receipt_times[name]
        assert json.loads(rows[name]["result_json"])["validation_run"] == (
            _final_result(name)["current_result"]["validation_run"]
        )
    assert reader.checkpoint(CAMPAIGN)["case_key"] == "third"
    assert reader.checkpoint(CAMPAIGN)["received_at"] == 129.0
    assert not workstation.exists()
