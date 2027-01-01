"""IT-101R3S1: recover a lost response via the authenticated hosted API.

Exercise the real worker using HTTPX MockTransport at the host boundary.
The isolated host double durably accepts and debits the original submission
before losing its response. The worker must recover through HTTP, not through
the IT-100 injected reconciliation callback or direct host database access.
The real host's request-key lookup and credit authorization have separate
tests; this test does not contact or provision any deployed host.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import sqlite3

import httpx

from app import railway_worker


ACCOUNT = "it101-r3s1-qa-account"
CAMPAIGN = "it101-r3s1-campaign"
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
    path = directory / "manifest.json"
    path.write_text(json.dumps({"revision": "it101-r3s1", "cases": cases}),
                    encoding="utf-8")
    return path


def _final_result(cycle_id, package_name):
    name = package_name.removesuffix(".xml")
    return {
        "cycle": {
            "customer_account_id": ACCOUNT,
            "validation_cycle_id": cycle_id,
            "current_validation_result_id": f"result-{name}",
        },
        "submissions": [{
            "validation_submission_id": f"submission-{name}",
            "package_name": package_name,
        }],
        "current_result": {
            "validation_result_id": f"result-{name}",
            "validation_submission_id": f"submission-{name}",
            "validation_run": {
                "run_id": f"host-run-{name}",
                "package_name": package_name,
                "data_validation_stage": "COMPLETED",
                "findings": [],
            },
        },
    }


def test_recover_a_lost_submission_response_through_the_host_api(
    tmp_path, monkeypatch,
):
    manifest = _manifest(tmp_path)
    storage = (tmp_path / "worker.sqlite3").resolve()
    host_storage = (tmp_path / "isolated-host.sqlite3").resolve()
    bearer = secrets.token_urlsafe(32)
    # Capture the real connection for test-owned host and inspection operations.
    # Only the worker store will be accessible through sqlite3.connect.
    test_connect = sqlite3.connect
    with closing(test_connect(host_storage)) as db, db:
        db.executescript("""
            CREATE TABLE accepted (
                account_id TEXT NOT NULL,
                request_key TEXT NOT NULL,
                package_name TEXT NOT NULL,
                cycle_id TEXT NOT NULL UNIQUE,
                document TEXT NOT NULL,
                PRIMARY KEY(account_id, request_key)
            );
            CREATE TABLE charges (
                cycle_id TEXT PRIMARY KEY REFERENCES accepted(cycle_id),
                account_id TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK(quantity=1)
            );
        """)

    def worker_connect(database, *args, **kwargs):
        # This is the worker's view, in which the host store is not mounted.
        assert str(database) in (
            str(storage), storage.as_uri() + "?mode=ro",
        ), "The independent worker must access only its own SQLite storage."
        return test_connect(database, *args, **kwargs)

    monkeypatch.setattr(railway_worker.sqlite3, "connect", worker_connect)
    posts = []
    lookups = []
    polls = []
    now = 0.0

    def host_evidence():
        with closing(test_connect(host_storage.as_uri() + "?mode=ro", uri=True)) as db:
            accepted = db.execute(
                "SELECT account_id, request_key, package_name, cycle_id "
                "FROM accepted ORDER BY package_name"
            ).fetchall()
            charged = db.execute(
                "SELECT account_id, cycle_id, quantity FROM charges ORDER BY cycle_id"
            ).fetchall()
            return accepted, charged

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + bearer
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]

        if request.method == "POST":
            assert route == ENDPOINT
            data = json.loads(request.content)
            package = data["package_name"]
            key = request.headers.get("Idempotency-Key")
            assert package in ("first.xml", "second.xml")
            assert data == {
                "customer_account_id": ACCOUNT,
                "package_name": package,
                "xml_text": (tmp_path / package).read_text(encoding="utf-8"),
            }
            assert key and key.strip()

            # Establish the Given: the key and case claim committed before
            # transmission. This is test instrumentation, not host behavior.
            with closing(test_connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
                claimed = db.execute(
                    "SELECT case_id, request_key FROM campaign_outstanding WHERE run_id=?",
                    (CAMPAIGN,),
                ).fetchone()
            assert claimed == (package.removesuffix(".xml"), key), (
                "SETUP: the stable original key must be durable before POST."
            )
            posts.append((now, package, key))

            # Model ordinary acceptance and one debit in the host's transaction.
            # A retry with the same key would return the same cycle; the worker
            # must nevertheless recover by GET rather than attempt a second POST.
            with closing(test_connect(host_storage)) as db, db:
                existing = db.execute(
                    "SELECT cycle_id FROM accepted WHERE account_id=? AND request_key=?",
                    (ACCOUNT, key),
                ).fetchone()
                if existing:
                    cycle_id = existing[0]
                else:
                    cycle_id = "cycle-" + package.removesuffix(".xml")
                    db.execute(
                        "INSERT INTO accepted VALUES (?, ?, ?, ?, ?)",
                        (ACCOUNT, key, package, cycle_id,
                         json.dumps(_final_result(cycle_id, package))),
                    )
                    db.execute("INSERT INTO charges VALUES (?, ?, 1)", (cycle_id, ACCOUNT))

            if package == "first.xml" and len(posts) == 1:
                # The transaction above committed, but the response is lost.
                raise httpx.ReadTimeout("Synthetic lost submission response", request=request)
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT, "validation_cycle_id": cycle_id,
            })

        assert request.method == "GET"
        assert not request.content, "Reconciliation must not transmit XML."
        if route.startswith(ENDPOINT + "/by-request-key/"):
            key = route.removeprefix(ENDPOINT + "/by-request-key/")
            lookups.append((now, key))
            with closing(test_connect(host_storage.as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute(
                    "SELECT cycle_id FROM accepted WHERE account_id=? AND request_key=?",
                    (ACCOUNT, key),
                ).fetchone()
            if row is None:
                return httpx.Response(404, json={"detail": "No accepted request."})
            return httpx.Response(200, json={
                "customer_account_id": ACCOUNT, "request_key": key,
                "validation_cycle_id": row[0],
            })

        assert route.startswith(ENDPOINT + "/")
        cycle_id = route.removeprefix(ENDPOINT + "/")
        polls.append((now, cycle_id))
        assert lookups, "The unknown cycle must be identified through the host lookup first."
        with closing(test_connect(host_storage.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT document FROM accepted WHERE account_id=? AND cycle_id=?",
                (ACCOUNT, cycle_id),
            ).fetchone()
        assert row is not None
        return httpx.Response(200, json=json.loads(row[0]))

    transport = httpx.MockTransport(host)
    worker = railway_worker.CampaignWorker(storage, bearer, transport)
    worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

    def advance(instance, at):
        nonlocal now
        now = at
        return instance.advance_run(run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=at)

    lost = advance(worker, 0.0)
    assert len(posts) == 1
    _, package, original_key = posts[0]
    assert package == "first.xml"
    assert lost["received_at"] is None
    assert lost["next_eligible_at"] is None
    assert worker.checkpoint(CAMPAIGN) is None
    assert not lookups and not polls
    expected_host = ([(ACCOUNT, original_key, "first.xml", "cycle-first")],
                     [(ACCOUNT, "cycle-first", 1)])
    assert host_evidence() == expected_host

    # No submission receipt, no in-memory state, no reconciliation callback.
    # Only the durable worker store, bearer credential and HTTP transport.
    del worker
    replacement = railway_worker.CampaignWorker(storage, bearer, transport)
    received = None
    for _ in range(3):
        received = advance(replacement, 8.0)
        if replacement.checkpoint(CAMPAIGN) is not None:
            break

    assert lookups, (
        "IT-101R3S1 requires the replacement worker to make the authenticated "
        "GET /validation-cycles/by-request-key/{request_key} over HTTP."
    )
    assert all(key == original_key for _, key in lookups)
    assert polls and all(cycle == "cycle-first" for _, cycle in polls)
    assert posts == [(0.0, "first.xml", original_key)], "Do not resubmit M."
    assert host_evidence() == expected_host, "Do not create another acceptance or debit."
    assert received["status"] == "RECEIVED"
    assert received["validation_cycle_id"] == "cycle-first"
    assert received["submission_id"] == "submission-first"
    assert received["validation_run"] == _final_result(
        "cycle-first", "first.xml"
    )["current_result"]["validation_run"]
    assert received["received_at"] == 8.0
    assert received["next_eligible_at"] == 10.5

    checkpoint = {
        "case_key": "first", "received_at": 8.0, "next_eligible_at": 10.5,
    }
    assert replacement.checkpoint(CAMPAIGN) == checkpoint
    with closing(test_connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        recorded = db.execute(
            "SELECT cycle_id, received_at, next_eligible_at, result_json "
            "FROM campaign_receipts WHERE run_id=? AND case_id=?",
            (CAMPAIGN, "first"),
        ).fetchone()
    assert recorded is not None
    assert recorded[:3] == ("cycle-first", 8.0, 10.5)
    assert json.loads(recorded[3])["validation_run"] == received["validation_run"]

    # Confirm the receipt and pacing survive another worker replacement.
    restarted = railway_worker.CampaignWorker(storage, bearer, transport)
    assert restarted.checkpoint(CAMPAIGN) == checkpoint
    for at in (9.0, 10.49):
        advance(restarted, at)
        assert posts == [(0.0, "first.xml", original_key)]
        assert restarted.checkpoint(CAMPAIGN) == checkpoint
        assert host_evidence() == expected_host

    advance(restarted, 10.5)
    assert len(posts) == 2
    assert posts[1][:2] == (10.5, "second.xml")
    assert posts[1][2] and posts[1][2] != original_key
    assert host_evidence() == (
        expected_host[0] + [(ACCOUNT, posts[1][2], "second.xml", "cycle-second")],
        expected_host[1] + [(ACCOUNT, "cycle-second", 1)],
    )
