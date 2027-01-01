"""IT-101R3S2: an uncertain hosted lookup must not advance the campaign.

Use the actual independent worker, disposable worker SQLite storage and
HTTPX MockTransport. No live host or application database is accessed.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import sqlite3

import httpx
import pytest

from app.railway_worker import CampaignWorker


ACCOUNT = "it101-r3s2-qa-account"
CAMPAIGN = "it101-r3s2-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"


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
    path = directory / "manifest.json"
    path.write_text(
        json.dumps({"revision": "it101-r3s2", "cases": cases}),
        encoding="utf-8",
    )
    return path


def _outstanding(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT * FROM campaign_outstanding WHERE run_id=?", (CAMPAIGN,),
        ).fetchone()
        assert row is not None
        return dict(row)


def _assert_no_receipt(instance, storage, original_key, recorded_cycle, state):
    assert state["status"] == "PAUSED", (
        "IT-101R3S2: a nonauthoritative lookup must pause the outstanding case."
    )
    assert state["case_id"] == "first"
    assert state["received_at"] is None
    assert state["next_eligible_at"] is None
    assert "validation_run" not in state
    assert "submission_id" not in state
    assert instance.checkpoint(CAMPAIGN) is None

    durable = _outstanding(storage)
    assert durable["case_id"] == "first"
    assert durable["request_key"] == original_key
    assert durable["customer_account_id"] == ACCOUNT
    assert durable["cycle_id"] == recorded_cycle
    assert durable["received_at"] is None
    assert durable["result_json"] is None
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM campaign_receipts WHERE run_id=?",
            (CAMPAIGN,),
        ).fetchone()[0] == 0


@pytest.mark.parametrize(
    "condition",
    [
        "not-found",
        "unauthenticated",
        "forbidden",
        "host-unavailable",
        "lookup-timeout",
        "malformed-json",
        "missing-cycle-id",
        "contradictory-cycle-ids",
        "account-mismatch",
        "request-key-mismatch",
        "previously-recorded-cycle-conflict",
    ],
)
def test_pause_when_the_hosted_lookup_cannot_establish_an_authoritative_match(
    tmp_path, condition,
):
    storage = (tmp_path / "worker.sqlite3").resolve()
    manifest = _manifest(tmp_path)
    bearer = secrets.token_urlsafe(32)
    posts = []
    lookups = []
    polls = []
    recorded_cycle = (
        "cycle-first" if condition == "previously-recorded-cycle-conflict" else None
    )

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + bearer
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]

        if request.method == "POST":
            assert route == ENDPOINT
            data = json.loads(request.content)
            key = request.headers.get("Idempotency-Key")
            assert key and key.strip()
            posts.append((data["package_name"], key))
            assert len(posts) == 1, "IT-101R3S2: no additional POST is allowed."
            assert data["package_name"] == "first.xml"
            claim = _outstanding(storage)
            assert claim["case_id"] == "first" and claim["request_key"] == key
            assert not lookups and not polls

            if recorded_cycle is not None:
                # The original worker received its cycle identifier but not
                # its final result. The replacement must reconcile that ID.
                return httpx.Response(201, json={
                    "customer_account_id": ACCOUNT,
                    "validation_cycle_id": recorded_cycle,
                })
            raise httpx.ReadTimeout("Synthetic lost response", request=request)

        assert request.method == "GET"
        assert not request.content, "Lookup must not transmit report content."
        if route.startswith(ENDPOINT + "/by-request-key/"):
            key = route.removeprefix(ENDPOINT + "/by-request-key/")
            lookups.append(key)
            assert key == posts[0][1]

            if condition == "not-found":
                return httpx.Response(404, json={"detail": "No accepted request."})
            if condition == "unauthenticated":
                return httpx.Response(401, json={"detail": "Authentication required."})
            if condition == "forbidden":
                return httpx.Response(403, json={"detail": "Access denied."})
            if condition == "host-unavailable":
                return httpx.Response(503, json={"detail": "Evidence unavailable."})
            if condition == "lookup-timeout":
                raise httpx.ReadTimeout("Synthetic lookup timeout", request=request)
            if condition == "malformed-json":
                return httpx.Response(
                    200, content=b'{"customer_account_id":',
                    headers={"Content-Type": "application/json"},
                )

            receipt = {
                "customer_account_id": ACCOUNT,
                "request_key": key,
                "validation_cycle_id": "cycle-first",
            }
            if condition == "missing-cycle-id":
                del receipt["validation_cycle_id"]
            elif condition == "contradictory-cycle-ids":
                # Two conflicting identities cannot be authoritative. A
                # permissive JSON parser may silently select the last one.
                ambiguous = (
                    json.dumps(receipt)[:-1]
                    + ', "validation_cycle_id": "cycle-other"}'
                )
                return httpx.Response(
                    200, content=ambiguous.encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
            elif condition == "account-mismatch":
                receipt["customer_account_id"] = "different-account"
            elif condition == "request-key-mismatch":
                receipt["request_key"] = "different-request-key"
            elif condition == "previously-recorded-cycle-conflict":
                receipt["validation_cycle_id"] = "cycle-other"
            else:
                raise AssertionError("Unknown test condition")
            return httpx.Response(200, json=receipt)

        # A plausible final result must not make an unverified cycle safe.
        assert route.startswith(ENDPOINT + "/")
        cycle = route.removeprefix(ENDPOINT + "/")
        polls.append(cycle)
        return httpx.Response(200, json={
            "cycle": {
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": cycle,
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
        })

    transport = httpx.MockTransport(host)
    worker = CampaignWorker(storage, bearer, transport)
    worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=2.5)

    def advance(instance, at):
        return instance.advance_run(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=at,
        )

    # Establish a genuine outstanding case with a committed key, not an
    # artificially mutated worker state or a missing fixture.
    advance(worker, 0.0)
    assert len(posts) == 1 and posts[0][0] == "first.xml"
    original_key = posts[0][1]
    before = _outstanding(storage)
    assert before["request_key"] == original_key
    assert before["cycle_id"] == recorded_cycle
    assert before["received_at"] is None and before["result_json"] is None
    assert worker.checkpoint(CAMPAIGN) is None

    del worker
    replacement = CampaignWorker(storage, bearer, transport)
    state = advance(replacement, 8.0)
    assert lookups and all(key == original_key for key in lookups), (
        "SETUP: exercise the real authenticated request-key lookup."
    )
    _assert_no_receipt(replacement, storage, original_key, recorded_cycle, state)
    assert not polls
    assert posts == [("first.xml", original_key)]

    # Continuing to advance with the same uncertainty, even long after
    # any normal pacing delay, must never release the next case.
    for at in (10.5, 100.0):
        state = advance(replacement, at)
        _assert_no_receipt(replacement, storage, original_key, recorded_cycle, state)
        assert not polls
        assert posts == [("first.xml", original_key)]

    # The safety decision must also survive another worker replacement.
    restarted = CampaignWorker(storage, bearer, transport)
    state = advance(restarted, 200.0)
    _assert_no_receipt(restarted, storage, original_key, recorded_cycle, state)
    assert all(key == original_key for key in lookups)
    assert not polls
    assert posts == [("first.xml", original_key)]
