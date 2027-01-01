"""IT-100R13S2: exclusive ownership survives overlapping redeployments.

Exercise the autonomous worker service plus the existing single-step
entry point against the same durable worker storage. A live owner must
exclude all competing advances, even while waiting between cases.
A contender reports BUSY without altering the campaign or calling QA.

Simulate the owner stopping after a lost submission acknowledgement,
then allow a replacement to take over after a generously elapsed
ownership-recovery interval. The original request key must be reconciled
through the QA API before any successor can be sent.

The clock, host, credentials and two SQLite stores are disposable
fixtures. Host-side acceptance is performed only inside MockTransport;
the worker has no connection to the host application database.
"""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import httpx

from app import railway_worker


ACCOUNT = "it100-r13s2-qa-account"
CAMPAIGN = "it100-r13s2-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
TOKEN = "synthetic-qa-worker-service-token"
DELAY = 2.5
DURATION = 8.0
NAMES = ("first", "second", "third")


class _WorkerStopped(BaseException):
    """Simulate a worker process disappearing, not a validation failure."""


def _manifest(directory):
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
        "revision": "it100-r13s2-approved",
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


def test_prevent_overlapping_workers_after_redeployment(tmp_path, monkeypatch):
    volume = tmp_path / "worker-volume"
    manifest = _manifest(volume / "fixtures")
    storage = (volume / "worker.sqlite3").resolve()
    host_storage = (tmp_path / "host-application.sqlite3").resolve()
    real_connect = sqlite3.connect

    # Independent application-side ledger. The runner cannot mount it;
    # only the simulated protected host endpoint sees the accepted rows.
    with closing(real_connect(host_storage)) as db, db:
        db.execute("""
            CREATE TABLE accepted (
                account_id TEXT NOT NULL,
                request_key TEXT NOT NULL,
                package_name TEXT NOT NULL,
                cycle_id TEXT NOT NULL UNIQUE,
                PRIMARY KEY(account_id, request_key)
            )
        """)

    def worker_connect(database, *args, **kwargs):
        assert str(database) in (str(storage), storage.as_uri() + "?mode=ro"), (
            "IT-100R13S2: a worker cannot access the host application database."
        )
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(railway_worker.sqlite3, "connect", worker_connect)

    def outstanding():
        with closing(real_connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM campaign_outstanding WHERE run_id=?", (CAMPAIGN,),
            ).fetchone()
            return dict(row) if row is not None else None

    def receipts():
        with closing(real_connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            return {
                row["case_id"]: dict(row)
                for row in db.execute(
                    "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
                )
            }

    def accepted():
        with closing(real_connect(host_storage.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(
                "SELECT request_key, package_name, cycle_id FROM accepted ORDER BY package_name"
            ).fetchall()

    now = 100.0
    posts = []
    requests = []
    lookups = []
    delivered = {}
    sent = {}

    def transport_for(label):
        def host(request):
            assert request.headers.get("Authorization") == "Bearer " + TOKEN
            assert "cookie" not in request.headers
            assert request.url.params.get("customer_account_id") == ACCOUNT
            route = str(request.url).split("?", 1)[0]
            requests.append((now, label, request.method, route))

            if request.method == "POST":
                assert route == ENDPOINT
                payload = json.loads(request.content)
                name = payload["package_name"].removesuffix(".xml")
                assert len(posts) < len(NAMES) and name == NAMES[len(posts)]
                assert payload["xml_text"] == (manifest.parent / f"{name}.xml").read_text()
                key = request.headers.get("Idempotency-Key")
                claim = outstanding()
                assert key and key not in {entry[3] for entry in posts}
                assert claim["case_id"] == name and claim["request_key"] == key
                if posts:
                    previous = posts[-1][2]
                    assert previous in delivered and previous in receipts()
                    assert now >= delivered[previous] + DELAY

                with closing(real_connect(host_storage)) as db, db:
                    db.execute(
                        "INSERT INTO accepted VALUES (?, ?, ?, ?)",
                        (ACCOUNT, key, f"{name}.xml", f"cycle-{name}"),
                    )
                posts.append((now, label, name, key))
                sent[name] = now
                if name == "second":
                    # The accepted host transaction survives loss of the
                    # response and subsequent replacement of its worker.
                    raise httpx.ReadTimeout("Synthetic lost response", request=request)
                return httpx.Response(201, json={
                    "customer_account_id": ACCOUNT,
                    "validation_cycle_id": f"cycle-{name}",
                })

            assert request.method == "GET" and not request.content
            if route.startswith(ENDPOINT + "/by-request-key/"):
                key = route.removeprefix(ENDPOINT + "/by-request-key/")
                lookups.append((now, label, key))
                assert key == posts[1][3], "Reconcile the original durable request key."
                with closing(real_connect(host_storage.as_uri() + "?mode=ro", uri=True)) as db:
                    row = db.execute(
                        "SELECT cycle_id FROM accepted WHERE account_id=? AND request_key=?",
                        (ACCOUNT, key),
                    ).fetchone()
                assert row is not None
                return httpx.Response(200, json={
                    "customer_account_id": ACCOUNT,
                    "request_key": key,
                    "validation_cycle_id": row[0],
                })

            assert route.startswith(ENDPOINT + "/cycle-")
            name = route.removeprefix(ENDPOINT + "/cycle-")
            assert name in sent
            if name == "second":
                assert lookups, "Recover the unknown acceptance before polling it."
            if now < sent[name] + DURATION:
                return httpx.Response(202)
            assert name not in delivered
            delivered[name] = now
            return httpx.Response(200, json=_final_result(name))

        return httpx.MockTransport(host)

    owner = railway_worker.CampaignWorker(storage, TOKEN, transport_for("owner"))
    contender = railway_worker.CampaignWorker(storage, TOKEN, transport_for("contender"))
    owner.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

    def assert_busy(instance):
        before = (outstanding(), receipts(), accepted(), list(requests))
        state = instance.advance_run(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=now,
        )
        assert (outstanding(), receipts(), accepted(), requests) == before, (
            "IT-100R13S2: a competing worker must not dispatch, reconcile, "
            "or mutate the active owner's campaign."
        )
        assert state["status"] == "BUSY", (
            "The contender must report that exclusive ownership is unavailable."
        )

    def forbidden_sleep(seconds):
        raise AssertionError("A busy contender must not start an execution loop.")

    overlap_checked = False
    sleep_count = 0

    def owner_sleep(seconds):
        nonlocal now, overlap_checked, sleep_count
        assert seconds > 0
        sleep_count += 1
        assert sleep_count < 100
        now += seconds
        if not overlap_checked and now == 110.5:
            # The first result is committed and its pacing interval expires.
            # The deployed owner is still live. A second worker cannot claim
            # the next case through either public execution entry point.
            assert set(receipts()) == {"first"}
            assert_busy(contender)
            before = (outstanding(), receipts(), accepted(), list(requests))
            state = contender.run_campaign(
                run_id=CAMPAIGN, customer_account_id=ACCOUNT,
                clock=lambda: now, sleep=forbidden_sleep, poll_interval_seconds=0.5,
            )
            assert state["status"] == "BUSY"
            assert (outstanding(), receipts(), accepted(), requests) == before
            overlap_checked = True
        if len(posts) == 2:
            # Abrupt stop after accepted M+1, before its cycle ID is known.
            raise _WorkerStopped()

    try:
        owner.run_campaign(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT,
            clock=lambda: now, sleep=owner_sleep, poll_interval_seconds=0.5,
        )
    except _WorkerStopped:
        pass
    else:
        raise AssertionError("SETUP: stop the original worker with a lost response.")

    assert overlap_checked
    assert [(label, name) for _, label, name, _ in posts] == [
        ("owner", "first"), ("owner", "second"),
    ]
    original_key = posts[1][3]
    claim = outstanding()
    assert claim["case_id"] == "second" and claim["request_key"] == original_key
    assert claim["cycle_id"] is None and claim["received_at"] is None
    assert set(receipts()) == {"first"} and len(accepted()) == 2
    first = receipts()["first"]

    # Allow ample simulated time for an abandoned owner to become eligible
    # for replacement, without fixing a particular lease duration.
    now += 600.0
    replacement = railway_worker.CampaignWorker(
        storage, TOKEN, transport_for("replacement"),
    )
    stale_checked = False
    replacement_sleeps = 0

    def replacement_sleep(seconds):
        nonlocal now, stale_checked, replacement_sleeps
        assert seconds > 0
        replacement_sleeps += 1
        assert replacement_sleeps < 100
        now += seconds
        if not stale_checked and "second" in receipts():
            # The prior process unexpectedly wakes up while its replacement
            # owns the campaign. It cannot reclaim or submit the third case.
            assert_busy(owner)
            stale_checked = True

    final = replacement.run_campaign(
        run_id=CAMPAIGN, customer_account_id=ACCOUNT,
        clock=lambda: now, sleep=replacement_sleep, poll_interval_seconds=0.5,
    )
    assert final["status"] == "COMPLETED"
    assert stale_checked
    assert lookups and all(label == "replacement" and key == original_key
                           for _, label, key in lookups)
    assert [(label, name) for _, label, name, _ in posts] == [
        ("owner", "first"), ("owner", "second"), ("replacement", "third"),
    ]
    assert posts[-1][0] >= delivered["second"] + DELAY
    assert len(accepted()) == 3
    rows = receipts()
    assert set(rows) == set(NAMES) and rows["first"] == first
    assert rows["second"]["dispatched_at"] == posts[1][0]
    assert rows["second"]["received_at"] == delivered["second"]
    assert rows["second"]["cycle_id"] == "cycle-second"
    assert json.loads(rows["second"]["result_json"])["validation_run"] == (
        _final_result("second")["current_result"]["validation_run"]
    )
    assert replacement.checkpoint(CAMPAIGN)["case_key"] == "third"
