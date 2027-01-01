"""IT-100R11S9: the final receipt closes an unattended campaign immediately.

Advance the independent worker across midnight with a synthetic clock,
disposable SQLite storage and HTTPX MockTransport. No live host, operator
session or real overnight wait is required.

COMPLETED is a terminal campaign state, not a passing release decision.
The existing per-file timing evidence remains intact.
"""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import secrets
import sqlite3

import httpx

from app.railway_worker import CampaignWorker


ACCOUNT = "it100-r11s9-qa-account"
CAMPAIGN = "it100-r11s9-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
START = datetime(2026, 12, 29, 23, 59, 45, tzinfo=timezone.utc).timestamp()
DURATION = 8.0
DELAY = 30.0


def _manifest(directory):
    cases = []
    for name in ("first", "last"):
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
        "revision": "it100-r11s9",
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


def _receipts(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            row["case_id"]: dict(row)
            for row in db.execute(
                "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
            )
        }


def test_finish_an_unattended_campaign_without_an_extra_delay(tmp_path):
    manifest = _manifest(tmp_path)
    storage = (tmp_path / "worker.sqlite3").resolve()
    bearer = secrets.token_urlsafe(32)
    posts = []
    requests = []
    sent_at = {}
    now = START

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + bearer
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]
        requests.append((now, request.method, route))

        if request.method == "POST":
            assert route == ENDPOINT
            payload = json.loads(request.content)
            name = payload["package_name"].removesuffix(".xml")
            assert name in ("first", "last") and name not in sent_at
            assert payload["xml_text"] == (tmp_path / f"{name}.xml").read_text(
                encoding="utf-8",
            )
            key = request.headers.get("Idempotency-Key")
            assert key and key not in {item[2] for item in posts}
            posts.append((now, name, key))
            sent_at[name] = now
            assert len(posts) <= 2, "No further file may be submitted."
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

    first_received = START + DURATION
    last_sent = first_received + DELAY
    last_received = last_sent + DURATION

    # The worker advances across midnight without any operator action.
    assert datetime.fromtimestamp(START, timezone.utc).date() != (
        datetime.fromtimestamp(last_received, timezone.utc).date()
    )
    state = advance(worker, START)
    assert state["status"] != "COMPLETED"
    state = advance(worker, first_received)
    assert state["status"] != "COMPLETED", "The first receipt is not campaign completion."
    assert state["received_at"] == first_received
    assert state["next_eligible_at"] == last_sent
    first = _receipts(storage)["first"]

    advance(worker, last_sent - 0.25)
    assert [(at, name) for at, name, _ in posts] == [(START, "first")]
    state = advance(worker, last_sent)
    assert state["status"] != "COMPLETED"
    state = advance(worker, last_received - 0.25)
    assert state["status"] != "COMPLETED", "An outstanding final case cannot close the run."
    assert state["received_at"] is None
    assert _receipts(storage) == {"first": first}

    # This call delivers and records the final result. The campaign must
    # already be closed when the call returns, not on a later scheduler tick.
    state = advance(worker, last_received)
    assert state["received_at"] == last_received
    assert state["case_id"] == "last"
    rows = _receipts(storage)
    assert set(rows) == {"first", "last"}
    assert rows["first"] == first
    assert rows["last"]["received_at"] == last_received
    assert rows["last"]["duration_seconds"] == DURATION
    assert json.loads(rows["last"]["result_json"])["validation_run"] == (
        _result("last")["current_result"]["validation_run"]
    )
    assert [(at, name) for at, name, _ in posts] == [
        (START, "first"), (last_sent, "last"),
    ]
    assert state["status"] == "COMPLETED", (
        "IT-100R11S9: receiving and recording the last final result must "
        "close the campaign immediately, without waiting another delay."
    )

    # The terminal state must survive worker replacement and subsequent
    # unattended scheduler ticks both before and after the unused delay.
    completed_requests = list(requests)
    restarted = CampaignWorker(storage, bearer, transport)
    for at in (last_received, last_received + 0.5,
               last_received + DELAY, last_received + 3600):
        state = advance(restarted, at)
        assert state["status"] == "COMPLETED"
        assert state["received_at"] == last_received
        assert state["case_id"] == "last"
        assert _receipts(storage) == rows
        assert requests == completed_requests, "A closed campaign must not contact the host."
