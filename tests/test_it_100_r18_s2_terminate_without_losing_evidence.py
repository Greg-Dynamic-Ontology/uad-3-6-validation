"""IT-100R18S2 — Terminate without losing evidence.

Exercise an authorized operator's termination command over the worker's
HTTP boundary, with an independent service loop, simulated QA host, fake
clock and disposable worker volume. Never contact a deployed system.

Proposed control contract: POST /campaigns/{run_id}/terminate accepts
termination; the existing status endpoint eventually reports TERMINATED.
POST /resume on the terminated run rejects the state conflict (HTTP 409).
The worker persists the accepted command in campaign_control_audit with
run_id, command, actor_id, occurred_at (UTC seconds), and outcome.
"""
from contextlib import closing
from hashlib import sha256
import json
import math
import secrets
import sqlite3

from fastapi.testclient import TestClient
import httpx
import pytest

from app import railway_worker


ACCOUNT = "it100-r18s2-qa-account"
CAMPAIGN = "it100-r18s2-active-campaign"
OPERATOR = "authorized-termination-operator"
PERMISSION = "control_campaign"
QA_ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
ORIGIN = "https://campaign-control.invalid"
CONTROL_PATH = f"/campaigns/{CAMPAIGN}"
NAMES = ("first", "second", "third")
START = 100.0
DURATION = 8.0
DELAY = 2.5
FIRST_RECEIVED = 108.0
SECOND_SENT = 110.5
SECOND_RECEIVED = 118.5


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
            # Retain evidence of a real constraint mismatch as well as a pass.
            "expected_findings": [{
                "constraint_key": "reviewed-target",
                "message_id": "M1",
                "severity": "Fatal",
                "path": "/MESSAGE/CASE",
            }] if name == "first" else [],
        })
    path = directory / "manifest.json"
    path.write_text(json.dumps({
        "revision": "it100-r18s2-reviewed-suite", "cases": cases,
    }), encoding="utf-8")
    return path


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
                "passed": True,
                "findings": [],
            },
        },
    }


def _receipts(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            row["case_id"]: dict(row) for row in db.execute(
                "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
            )
        }


def _termination_audit(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='campaign_control_audit'"
        ).fetchone(), "IT-100R18S2: termination requires a durable command audit."
        return db.execute(
            "SELECT command, actor_id, occurred_at, outcome "
            "FROM campaign_control_audit WHERE run_id=? AND command='terminate'",
            (CAMPAIGN,),
        ).fetchall()


@pytest.mark.parametrize("phase", [
    "during-delay", "outstanding", "lost-submission-response",
])
def test_terminate_without_losing_evidence(tmp_path, monkeypatch, phase):
    worker_root = tmp_path / "worker-volume"
    worker_root.mkdir()
    manifest = _manifest(worker_root)
    original_manifest = manifest.read_bytes()
    storage = (worker_root / "worker.sqlite3").resolve()
    service_credential = secrets.token_urlsafe(32)
    operator_proof = secrets.token_urlsafe(32)
    terminate_at = 108.5 if phase == "during-delay" else 111.0
    expected_completed = ("first",) if phase == "during-delay" else ("first", "second")
    now = START
    terminated = False
    receipts_before = None
    posts, requests, grants, lookups = [], [], [], []
    accepted = {}
    sleeps = 0

    def forbidden_network(*args, **kwargs):
        raise AssertionError("SETUP: no live HTTP network is permitted.")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden_network)

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + service_credential
        assert request.url.params.get("customer_account_id") == ACCOUNT
        assert request.headers.get("X-Test-Operator-Proof") is None
        route = str(request.url).split("?", 1)[0]
        requests.append((now, request.method, route))
        if request.method == "POST":
            assert not terminated, "IT-100R18S2: termination must prevent every successor POST."
            assert route == QA_ENDPOINT
            data = json.loads(request.content)
            name = data["package_name"].removesuffix(".xml")
            assert name == NAMES[len(posts)]
            assert data["xml_text"] == (worker_root / f"{name}.xml").read_text(encoding="utf-8")
            key = request.headers.get("Idempotency-Key")
            assert key and key not in accepted
            accepted[key] = (name, now)
            posts.append((now, name, key))
            if name == "second" and phase == "lost-submission-response":
                # The host accepted the XML, but its acknowledgement was lost.
                raise httpx.ReadTimeout("Simulated lost response", request=request)
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT, "validation_cycle_id": f"cycle-{name}",
            })

        assert request.method == "GET" and not request.content
        if route.startswith(QA_ENDPOINT + "/by-request-key/"):
            key = route.removeprefix(QA_ENDPOINT + "/by-request-key/")
            assert key in accepted, "Recovery must use the original accepted request key."
            name, _ = accepted[key]
            lookups.append(key)
            return httpx.Response(200, json={
                "customer_account_id": ACCOUNT,
                "request_key": key,
                "validation_cycle_id": f"cycle-{name}",
            })

        assert route.startswith(QA_ENDPOINT + "/cycle-")
        name = route.removeprefix(QA_ENDPOINT + "/cycle-")
        sent = [at for case, at in accepted.values() if case == name]
        assert len(sent) == 1
        if now < sent[0] + DURATION:
            return httpx.Response(202)
        return httpx.Response(200, json=_result(name))

    transport = httpx.MockTransport(host)
    worker = railway_worker.CampaignWorker(storage, service_credential, transport)
    worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

    def authenticate(request):
        if request.headers.get("X-Test-Operator-Proof") == operator_proof:
            return OPERATOR
        return None

    def authorize(actor_id, run_id, permission):
        grants.append((actor_id, run_id, permission))
        return (actor_id, run_id, permission) == (OPERATOR, CAMPAIGN, PERMISSION)

    def control_client(instance):
        app = railway_worker.create_campaign_control_app(
            worker=instance, authenticate=authenticate, authorize=authorize,
            clock=lambda: now, initial_duration_seconds=DURATION,
        )
        return TestClient(app, base_url=ORIGIN)

    headers = {
        "X-Test-Operator-Proof": operator_proof,
        "Origin": ORIGIN, "Sec-Fetch-Site": "same-origin",
    }

    def status(client):
        before = list(requests)
        response = client.get(CONTROL_PATH, headers=headers)
        assert response.status_code == 200, response.text
        assert requests == before, "Status inspection cannot poll the QA host."
        return response.json()

    def assert_resume_denied(client):
        before = list(requests)
        response = client.post(f"{CONTROL_PATH}/resume", headers=headers)
        assert response.status_code == 409, (
            "IT-100R18S2: a terminated run cannot resume; "
            f"received HTTP {response.status_code}."
        )
        assert requests == before

    with control_client(worker) as client:
        def sleep(seconds):
            nonlocal now, sleeps, terminated, receipts_before
            assert type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0
            sleeps += 1
            assert sleeps < 150, "Worker must settle termination without an unbounded wait."
            now += seconds
            assert now <= 160.0
            if now == terminate_at and not terminated:
                # Observe an actually active run with a durable earlier result.
                prior = status(client)
                assert prior["completed_cases"] == 1 and prior["remaining_cases"] == 2
                receipts_before = _receipts(storage)
                assert set(receipts_before) == {"first"}
                assert receipts_before["first"]["received_at"] == FIRST_RECEIVED
                assert json.loads(receipts_before["first"]["result_json"])["outcome"] == "FAIL"
                assert [(at, name) for at, name, _ in posts] == (
                    [(START, "first")] if phase == "during-delay" else
                    [(START, "first"), (SECOND_SENT, "second")]
                )
                before, grants_before = list(requests), len(grants)
                response = client.post(f"{CONTROL_PATH}/terminate", headers=headers)
                assert response.status_code in (200, 202), (
                    "IT-100R18S2: an authorized operator must be able to terminate "
                    f"an active run; received HTTP {response.status_code}."
                )
                assert grants[grants_before:] == [(OPERATOR, CAMPAIGN, PERMISSION)]
                assert requests == before, "Termination itself must not send or poll XML."
                terminated = True
                assert _receipts(storage) == receipts_before
                # Audit acceptance at the time of the command, not the later receipt.
                assert _termination_audit(storage) == [
                    ("terminate", OPERATOR, terminate_at, "ACCEPTED"),
                ]
                # A resume attempted even before reconciliation completes is forbidden.
                assert_resume_denied(client)

        final = worker.run_campaign(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT,
            clock=lambda: now, sleep=sleep, poll_interval_seconds=0.5,
        )
        assert terminated, "SETUP: the operator did not get to terminate the active run."
        assert final["status"] == "TERMINATED", (
            "IT-100R18S2: partial campaigns must end as TERMINATED, not COMPLETED."
        )
        assert [name for _, name, _ in posts] == list(expected_completed)
        receipts = _receipts(storage)
        assert set(receipts) == set(expected_completed)
        assert receipts["first"] == receipts_before["first"], "Earlier evidence was changed."
        if phase != "during-delay":
            second = receipts["second"]
            evidence = json.loads(second["result_json"])
            assert second["cycle_id"] == "cycle-second"
            assert second["received_at"] == SECOND_RECEIVED
            assert evidence["submission_id"] == "submission-second"
            assert evidence["outcome"] == "PASS"
            assert second["duration_seconds"] == DURATION
        if phase == "lost-submission-response":
            assert posts[1][2] in lookups, "Lost response was not reconciled by its original key."
        view = status(client)
        assert view["status"] == "TERMINATED"
        assert view["total_cases"] == len(NAMES)
        assert view["completed_cases"] == len(expected_completed)
        assert view["remaining_cases"] == len(NAMES) - len(expected_completed)
        assert view["last_result"]["case_id"] == expected_completed[-1]
        assert view["estimated_completion_at"] is None

    # A fresh process, long after the former pacing deadline, cannot reopen the run.
    saved_audit = _termination_audit(storage)
    assert saved_audit == [("terminate", OPERATOR, terminate_at, "ACCEPTED")]
    saved_requests = list(requests)
    now = 1000.0
    restarted = railway_worker.CampaignWorker(storage, service_credential, transport)
    with control_client(restarted) as client:
        assert status(client)["status"] == "TERMINATED"
        assert_resume_denied(client)

        def unexpected_sleep(seconds):
            raise AssertionError("A settled terminated run must not wait for another case.")

        final = restarted.run_campaign(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT,
            clock=lambda: now, sleep=unexpected_sleep, poll_interval_seconds=0.5,
        )
        assert final["status"] == "TERMINATED"
        assert status(client)["remaining_cases"] == len(NAMES) - len(expected_completed)
    assert requests == saved_requests, "Restart or attempted resume recontacted the host."
    assert _receipts(storage) == receipts
    assert _termination_audit(storage) == saved_audit
    assert manifest.read_bytes() == original_manifest
