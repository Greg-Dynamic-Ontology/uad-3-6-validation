"""IT-100R11S6: record immutable per-file timing evidence.

The existing worker clock argument is supplied as UTC Unix seconds.
In addition to the existing receipt fields, the durable campaign_receipts
record must retain dispatched_at, duration_seconds and delay_seconds.
These are the timing inputs needed by the later pilot report.

Exercise ordinary and recovered submissions using synthetic XML and an
isolated HTTPX MockTransport. No live host or application database is used.
"""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import secrets
import sqlite3

import httpx
import pytest

from app.railway_worker import CampaignWorker


ACCOUNT = "it100-r11s6-qa-account"
CAMPAIGN = "it100-r11s6-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
UTC_START = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
START = UTC_START.timestamp()
DELAY = 2.5


def _manifest(directory):
    cases = []
    for name in ("first", "second"):
        xml = f"<MESSAGE><CASE>{name}</CASE></MESSAGE>".encode("utf-8")
        (directory / f"{name}.xml").write_bytes(xml)
        cases.append({
            "case_id": name,
            "status": "READY",
            "xml_path": f"{name}.xml",
            "xml_digest": sha256(xml).hexdigest(),
        })
    manifest = directory / "manifest.json"
    manifest.write_text(
        json.dumps({"revision": "it100-r11s6", "cases": cases}),
        encoding="utf-8",
    )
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
                "findings": [{"finding_id": f"finding-{name}"}],
            },
        },
    }


def _receipts(storage):
    with closing(sqlite3.connect(storage.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            row["case_id"]: dict(row)
            for row in db.execute(
                "SELECT * FROM campaign_receipts WHERE run_id=?",
                (CAMPAIGN,),
            )
        }


@pytest.mark.parametrize("submission", ["ordinary", "lost-response"])
def test_record_the_timing_evidence_for_each_file(tmp_path, submission):
    storage = (tmp_path / "worker.sqlite3").resolve()
    manifest = _manifest(tmp_path)
    bearer = secrets.token_urlsafe(32)
    posts = []
    lookups = []
    polls = []
    duplicates_delivered = []
    now = START

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + bearer
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]

        if request.method == "POST":
            assert route == ENDPOINT
            data = json.loads(request.content)
            name = data["package_name"].removesuffix(".xml")
            assert name in ("first", "second")
            assert data["xml_text"] == (tmp_path / f"{name}.xml").read_text(encoding="utf-8")
            key = request.headers.get("Idempotency-Key")
            assert key and key not in {item[2] for item in posts}
            posts.append((now, name, key))
            assert len(posts) <= 2

            if name == "first" and submission == "lost-response":
                # The response is lost, but the accepted case can be recovered
                # by its original durable key.
                raise httpx.ReadTimeout("Synthetic lost response", request=request)
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": f"cycle-{name}",
            })

        assert request.method == "GET"
        if route.startswith(ENDPOINT + "/by-request-key/"):
            key = route.removeprefix(ENDPOINT + "/by-request-key/")
            lookups.append(key)
            assert submission == "lost-response"
            assert key == posts[0][2]
            return httpx.Response(200, json={
                "customer_account_id": ACCOUNT,
                "request_key": key,
                "validation_cycle_id": "cycle-first",
            })

        polls.append(route)
        if route == ENDPOINT + "/cycle-first":
            if now < START + 8:
                return httpx.Response(202)
            return httpx.Response(200, json=_result("first"))

        assert route == ENDPOINT + "/cycle-second"
        if now < START + 17:
            # The host delivers M's same completed result again while M+1
            # is outstanding. It is not the final result for M+1.
            duplicates_delivered.append(now)
            return httpx.Response(200, json=_result("first"))
        return httpx.Response(200, json=_result("second"))

    transport = httpx.MockTransport(host)
    worker = CampaignWorker(storage, bearer, transport)
    worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

    def advance(instance, offset):
        nonlocal now
        now = START + offset
        return instance.advance_run(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=now,
        )

    # M is sent at 12:00:00 UTC. Its final result is delivered eight seconds
    # later, not at the earlier acknowledgement or server-completion time.
    state = advance(worker, 0)
    assert state["received_at"] is None
    assert len(posts) == 1
    assert worker.checkpoint(CAMPAIGN) is None
    assert _receipts(storage) == {}

    if submission == "lost-response":
        # Preserve the original send time across replacement of the worker,
        # even though the initial acceptance response never arrived.
        worker = CampaignWorker(storage, bearer, transport)
        advance(worker, 6)
        assert lookups == [posts[0][2]]

    state = advance(worker, 6)
    assert state["received_at"] is None
    assert _receipts(storage) == {}
    state = advance(worker, 8)
    assert state["received_at"] == START + 8
    assert state["next_eligible_at"] == START + 10.5
    assert set(_receipts(storage)) == {"first"}
    first = _receipts(storage)["first"]
    first_checkpoint = worker.checkpoint(CAMPAIGN)

    # Reading a saved receipt after a restart must not reset it or ship
    # the successor while the original delay is still running.
    restarted = CampaignWorker(storage, bearer, transport)
    for offset in (8.5, 9, 10.25):
        advance(restarted, offset)
        assert len(posts) == 1
        assert _receipts(storage) == {"first": first}
        assert restarted.checkpoint(CAMPAIGN) == first_checkpoint

    advance(restarted, 10.5)
    assert [(at, name) for at, name, _ in posts] == [
        (START, "first"), (START + 10.5, "second"),
    ]

    # Deliver the duplicate of M twice through the actual polling path.
    # No new receipt or pacing deadline can be established for M or M+1.
    for offset in (11, 14):
        state = advance(restarted, offset)
        assert state["case_id"] == "second"
        assert state["received_at"] is None
        assert state["next_eligible_at"] is None
        assert len(posts) == 2
        assert _receipts(storage) == {"first": first}
        assert restarted.checkpoint(CAMPAIGN) == first_checkpoint
    assert duplicates_delivered == [START + 11, START + 14]

    state = advance(restarted, 17)
    assert state["received_at"] == START + 17
    assert state["next_eligible_at"] == START + 19.5
    assert len(posts) == 2

    # Observe the durable records independently of either worker instance.
    rows = _receipts(storage)
    assert set(rows) == {"first", "second"}
    assert rows["first"] == first, "A duplicate cannot overwrite original evidence."
    required = {
        "case_id", "dispatched_at", "received_at", "duration_seconds",
        "delay_seconds", "result_json", "next_eligible_at",
    }
    for name, sent, received in (("first", 0, 8), ("second", 10.5, 17)):
        record = rows[name]
        assert required <= set(record), (
            "IT-100R11S6: every durable receipt must contain UTC send and "
            "receipt timestamps, elapsed time, configured delay, result and case ID; "
            f"missing fields: {sorted(required - set(record))}"
        )
        assert record["case_id"] == name
        assert record["dispatched_at"] == START + sent
        assert record["received_at"] == START + received
        assert record["duration_seconds"] == received - sent
        assert record["delay_seconds"] == DELAY
        assert record["next_eligible_at"] == START + received + DELAY
        # The persisted timestamps are UTC Unix instants, not a local clock.
        assert datetime.fromtimestamp(record["dispatched_at"], timezone.utc) == (
            datetime.fromtimestamp(START + sent, timezone.utc)
        )
        assert datetime.fromtimestamp(record["received_at"], timezone.utc) == (
            datetime.fromtimestamp(START + received, timezone.utc)
        )
        evidence = json.loads(record["result_json"])
        assert evidence["submission_id"] == f"submission-{name}"
        assert evidence["validation_run"] == _result(name)["current_result"]["validation_run"]

    # Repeated advance while the last delay is pending cannot alter evidence.
    advance(restarted, 18)
    assert _receipts(storage) == rows
    assert len(posts) == 2
