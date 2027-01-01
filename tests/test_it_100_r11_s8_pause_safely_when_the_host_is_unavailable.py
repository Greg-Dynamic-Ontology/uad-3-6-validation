"""IT-100R11S8: safely recover an outstanding case after a host outage.

Use the worker's supplied clock, disposable SQLite storage and HTTPX
MockTransport. The existing authenticated request-key lookup doubles as
a read-only reachability check; no separate health endpoint is assumed.

Check that attempts are bounded without prescribing a retry interval:
one request per advance, finite HTTP timeouts, and no repeated checks
while the clock remains unchanged after a failed check. Recovery is
exercised with generously spaced simulated advances, not real sleeps.
"""
from contextlib import closing
from hashlib import sha256
import json
import math
import secrets
import sqlite3

import httpx

from app.railway_worker import CampaignWorker


ACCOUNT = "it100-r11s8-qa-account"
CAMPAIGN = "it100-r11s8-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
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
    manifest.write_text(json.dumps({
        "revision": "it100-r11s8",
        "cases": cases,
    }), encoding="utf-8")
    return manifest


def _result():
    return {
        "cycle": {
            "customer_account_id": ACCOUNT,
            "validation_cycle_id": "cycle-first",
            "current_validation_result_id": "result-first",
        },
        "submissions": [{
            "validation_submission_id": "submission-first",
            "package_name": "first.xml",
        }],
        "current_result": {
            "validation_result_id": "result-first",
            "validation_submission_id": "submission-first",
            "validation_run": {
                "run_id": "host-run-first",
                "package_name": "first.xml",
                "data_validation_stage": "COMPLETED",
                "findings": [],
            },
        },
    }


def _outstanding(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return dict(db.execute(
            "SELECT * FROM campaign_outstanding WHERE run_id=?", (CAMPAIGN,),
        ).fetchone())


def _receipts(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            row["case_id"]: dict(row)
            for row in db.execute(
                "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
            )
        }


def test_pause_safely_when_the_host_is_unavailable(tmp_path):
    manifest = _manifest(tmp_path)
    storage = (tmp_path / "worker.sqlite3").resolve()
    bearer = secrets.token_urlsafe(32)
    now = 0.0
    reachable = False
    final_available = False
    requests = []
    posts = []
    successful_lookups = []
    pending_polls = []
    delivered = []

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + bearer
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]
        requests.append((now, request.method, route))

        # Each network operation must be bounded. MockTransport exercises
        # the request configuration without actually waiting for a timeout.
        timeout = request.extensions.get("timeout", {})
        for operation in ("connect", "read", "write", "pool"):
            limit = timeout.get(operation)
            assert isinstance(limit, (int, float)) and math.isfinite(limit) and limit > 0

        if request.method == "POST":
            assert route == ENDPOINT
            payload = json.loads(request.content)
            name = payload["package_name"].removesuffix(".xml")
            key = request.headers.get("Idempotency-Key")
            assert key and key not in {item[2] for item in posts}
            posts.append((now, name, key))
            if len(posts) == 1:
                assert name == "first"
                assert _outstanding(storage)["request_key"] == key
                # The host accepted M, but its acknowledgement was lost.
                raise httpx.ReadTimeout("Synthetic lost submission response", request=request)

            assert len(posts) == 2 and name == "second", "Never retransmit M."
            assert reachable and delivered, "Never submit M+1 during the outage."
            assert now >= delivered[0] + DELAY
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": "cycle-second",
            })

        assert request.method == "GET" and not request.content
        lookup = ENDPOINT + "/by-request-key/" + posts[0][2]
        assert route in (lookup, ENDPOINT + "/cycle-first"), (
            "Only read-only checks of the original outstanding request are allowed."
        )
        if not reachable:
            assert route == lookup, "Do not poll an unverified cycle."
            raise httpx.ConnectError("Synthetic host outage", request=request)

        if route == lookup:
            successful_lookups.append(now)
            return httpx.Response(200, json={
                "customer_account_id": ACCOUNT,
                "request_key": posts[0][2],
                "validation_cycle_id": "cycle-first",
            })

        assert successful_lookups, "Resolve the original request before polling its result."
        if not final_available:
            pending_polls.append(now)
            return httpx.Response(202)
        delivered.append(now)
        return httpx.Response(200, json=_result())

    worker = CampaignWorker(storage, bearer, httpx.MockTransport(host))
    worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

    def advance(at):
        nonlocal now
        now = at
        before = len(requests)
        state = worker.advance_run(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=now,
        )
        assert len(requests) - before <= 1, (
            "IT-100R11S8: an advance must not enter an unbounded retry loop."
        )
        return state

    def assert_unreceived(state):
        assert state["case_id"] == "first"
        assert state["received_at"] is None and state["next_eligible_at"] is None
        assert len(posts) == 1
        claim = _outstanding(storage)
        assert claim["request_key"] == posts[0][2]
        assert claim["received_at"] is None and claim["result_json"] is None
        assert worker.checkpoint(CAMPAIGN) is None
        assert _receipts(storage) == {}

    state = advance(0.0)
    assert state["status"] == "PAUSED"
    assert_unreceived(state)

    # Demonstrate an actual unavailable read-only lookup, allowing the
    # implementation to choose its own positive retry interval.
    for at in (10.0, 60.0, 120.0, 240.0, 480.0):
        state = advance(at)
        assert state["status"] == "PAUSED"
        assert_unreceived(state)
        if len(requests) > 1:
            break
    assert len(requests) > 1, "SETUP: exercise at least one unavailable status check."
    assert requests[-1][1] == "GET"

    # A fast caller cannot create a busy retry loop during the outage.
    outage_check = now
    request_count = len(requests)
    for _ in range(5):
        state = advance(outage_check)
        assert state["status"] == "PAUSED"
        assert_unreceived(state)
    assert len(requests) == request_count, (
        "IT-100R11S8: repeated advances at one instant cannot flood the unavailable host."
    )

    for at in (outage_check + 60, outage_check + 120):
        state = advance(at)
        assert state["status"] == "PAUSED"
        assert_unreceived(state)
    assert all(method == "GET" for _, method, _ in requests[1:])

    # Network recovery alone is not a validation receipt. Allow repeated,
    # spaced advances to recover the original accepted cycle and observe
    # a pending result, without imposing a particular backoff duration.
    reachable = True
    recovery_at = outage_check + 600
    for step in range(12):
        state = advance(recovery_at + 300 * step)
        assert_unreceived(state)
        if pending_polls:
            break
    assert successful_lookups and pending_polls, (
        "IT-100R11S8: after a transient outage, resume bounded read-only "
        "reconciliation of the original request; do not remain permanently paused."
    )
    assert _outstanding(storage)["cycle_id"] == "cycle-first"

    # Only delivery of the original correlated final result starts DELAY.
    final_available = True
    receive_at = now + 300
    for step in range(12):
        state = advance(receive_at + 300 * step)
        if delivered:
            break
        assert_unreceived(state)
    assert len(delivered) == 1
    receipt_at = delivered[0]
    assert state["received_at"] == receipt_at
    assert state["next_eligible_at"] == receipt_at + DELAY
    assert len(posts) == 1
    first = _receipts(storage)["first"]
    assert first["dispatched_at"] == 0.0
    assert first["received_at"] == receipt_at
    assert first["duration_seconds"] == receipt_at
    assert first["next_eligible_at"] == receipt_at + DELAY
    assert json.loads(first["result_json"])["validation_run"] == (
        _result()["current_result"]["validation_run"]
    )

    advance(receipt_at + DELAY - 0.01)
    assert len(posts) == 1
    advance(receipt_at + DELAY)
    assert [(at, name) for at, name, _ in posts] == [
        (0.0, "first"), (receipt_at + DELAY, "second"),
    ]
    assert _receipts(storage) == {"first": first}
