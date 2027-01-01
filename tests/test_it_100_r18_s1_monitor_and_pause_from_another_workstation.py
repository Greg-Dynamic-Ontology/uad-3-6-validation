"""IT-100R18S1: inspect and control a live worker through a remote HTTP boundary.

The worker owns the persistent manifest, SQLite database, service credential
and independent execution loop. A second-workstation client has only its
operator identity and campaign URL. Use an in-process ASGI client, a fake
clock and a synthetic QA host; do not deploy, start a real server or wait
overnight.

The proposed control-app factory accepts the worker and trusted authentication
and authorization callbacks. The remote operator needs an explicit
control_campaign grant for the named run. The status response provides the
fields needed for a display, including the existing R11S10 estimate.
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


ACCOUNT = "it100-r18s1-qa-account"
CAMPAIGN = "it100-r18s1-active-campaign"
OPERATOR = "authorized-campaign-operator"
PERMISSION = "control_campaign"
QA_ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
CONTROL_ORIGIN = "https://campaign-control.invalid"
CONTROL_PATH = f"/campaigns/{CAMPAIGN}"
NAMES = ("first", "second", "third")
DELAY = 2.5
DURATION = 8.0
START = 100.0
FIRST_RECEIVED = 108.0
SECOND_SENT = 110.5
PAUSE_AT = 111.0
SECOND_RECEIVED = 118.5
PACING_DEADLINE = 121.0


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
            # First case deliberately expects a finding the host misses.
            "expected_findings": [{
                "constraint_key": "reviewed-target",
                "message_id": "M1",
                "severity": "Fatal",
                "path": "/MESSAGE/CASE",
            }] if name == "first" else [],
        })
    manifest = directory / "manifest.json"
    manifest.write_text(json.dumps({
        "revision": "it100-r18s1-reviewed-suite", "cases": cases,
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
                "passed": True,
                "findings": [],
            },
        },
    }


def _snapshot(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.iterdump())


def _receipts(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            row["case_id"]: dict(row) for row in db.execute(
                "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
            )
        }


@pytest.mark.parametrize("resume_at", [119.0, 123.0], ids=[
    "resume-before-pacing-deadline",
    "resume-after-pacing-deadline",
])
def test_monitor_and_pause_from_another_workstation(tmp_path, monkeypatch, resume_at):
    worker_root = tmp_path / "worker-volume"
    worker_root.mkdir()
    manifest = _manifest(worker_root)
    storage = (worker_root / "worker.sqlite3").resolve()
    worker_credential = secrets.token_urlsafe(32)
    operator_proof = secrets.token_urlsafe(32)
    assert worker_credential != operator_proof
    now = START
    posts, requests, granted = [], [], []
    sent_at = {}
    paused = False
    resumed = False
    checked_receipt = False
    sleeps = 0

    def forbidden_network(*args, **kwargs):
        raise AssertionError("SETUP: no live HTTP network is permitted.")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden_network)

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + worker_credential
        assert request.url.params.get("customer_account_id") == ACCOUNT
        assert request.headers.get("X-Test-Operator-Proof") is None
        route = str(request.url).split("?", 1)[0]
        requests.append((now, request.method, route))
        if request.method == "POST":
            assert route == QA_ENDPOINT
            data = json.loads(request.content)
            name = data["package_name"].removesuffix(".xml")
            assert name == NAMES[len(posts)] and name not in sent_at
            assert data["xml_text"] == (worker_root / f"{name}.xml").read_text(encoding="utf-8")
            key = request.headers.get("Idempotency-Key")
            assert key and key not in {item[2] for item in posts}
            if name == "third":
                assert resumed, "Paused campaign sent a new XML."
                assert now >= max(PACING_DEADLINE, resume_at)
                assert set(_receipts(storage)) == {"first", "second"}
            sent_at[name] = now
            posts.append((now, name, key))
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT, "validation_cycle_id": f"cycle-{name}",
            })

        assert request.method == "GET" and not request.content
        assert route.startswith(QA_ENDPOINT + "/cycle-")
        name = route.removeprefix(QA_ENDPOINT + "/cycle-")
        assert name in sent_at
        if now < sent_at[name] + DURATION:
            return httpx.Response(202)
        return httpx.Response(200, json=_result(name))

    worker = railway_worker.CampaignWorker(storage, worker_credential, httpx.MockTransport(host))
    worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

    # The client simulates an already authenticated operator. The server's
    # grant check is independent of a role or actor claimed in a body.
    def authenticate(request):
        if request.headers.get("X-Test-Operator-Proof") == operator_proof:
            return OPERATOR
        return None

    def authorize(actor_id, run_id, permission):
        granted.append((actor_id, run_id, permission))
        return (actor_id, run_id, permission) == (OPERATOR, CAMPAIGN, PERMISSION)

    factory = getattr(railway_worker, "create_campaign_control_app", None)
    assert callable(factory), (
        "IT-100R18S1: expose an authenticated remote campaign status and "
        "pause/resume interface; local worker methods alone are insufficient."
    )
    app = factory(
        worker=worker, authenticate=authenticate, authorize=authorize,
        clock=lambda: now, initial_duration_seconds=DURATION,
    )

    headers = {
        "X-Test-Operator-Proof": operator_proof,
        "Origin": CONTROL_ORIGIN, "Sec-Fetch-Site": "same-origin",
    }
    with TestClient(app, base_url=CONTROL_ORIGIN) as client:
        def display(*, is_paused, current_case, completed, last_case, outcome, remaining):
            before, host_before = _snapshot(storage), list(requests)
            authorization_before = len(granted)
            response = client.get(CONTROL_PATH, headers=headers)
            assert response.status_code == 200, response.text
            view = response.json()
            assert granted[authorization_before:] == [(OPERATOR, CAMPAIGN, PERMISSION)]
            assert view["run_id"] == CAMPAIGN
            assert view["current_case_id"] == current_case
            assert view["paused"] is is_paused
            assert view["total_cases"] == 3
            assert view["completed_cases"] == completed
            assert view["remaining_cases"] == 3 - completed
            assert view["delay_seconds"] == DELAY
            assert view["estimated_remaining_seconds"] == remaining
            if is_paused:
                assert view["estimated_completion_at"] is None, (
                    "A paused campaign cannot promise a wall-clock completion time."
                )
            else:
                assert view["estimated_completion_at"] == now + remaining
            result = view["last_result"]
            assert result["case_id"] == last_case
            assert result["submission_id"] == f"submission-{last_case}"
            assert result["outcome"] == outcome
            assert result["received_at"] == {
                "first": FIRST_RECEIVED, "second": SECOND_RECEIVED,
                "third": max(PACING_DEADLINE, resume_at) + DURATION,
            }[last_case]
            assert _snapshot(storage) == before, "Monitoring must be read-only."
            assert requests == host_before, "Monitoring must not poll the validation host."
            assert worker_credential not in response.text
            assert "storage_path" not in view and "manifest_path" not in view
            assert json.dumps(str(storage)) not in response.text
            return view

        def command(name):
            host_before = list(requests)
            authorization_before = len(granted)
            response = client.post(f"{CONTROL_PATH}/{name}", headers=headers)
            assert response.status_code == 200, response.text
            assert granted[authorization_before:] == [(OPERATOR, CAMPAIGN, PERMISSION)]
            assert requests == host_before, "A control command must not submit or poll XML."

        def sleep(seconds):
            nonlocal now, sleeps, paused, resumed, checked_receipt
            assert type(seconds) in (float, int) and math.isfinite(seconds) and seconds > 0
            sleeps += 1
            assert sleeps < 130, "The independent worker must make bounded progress."
            now += seconds
            assert now <= 140.0

            if not paused and now == PAUSE_AT:
                assert [(at, name) for at, name, _ in posts] == [
                    (START, "first"), (SECOND_SENT, "second"),
                ]
                # Open the active run from the second workstation after the
                # first receipt but while the second validation is outstanding.
                display(is_paused=False, current_case="second", completed=1,
                        last_case="first", outcome="FAIL", remaining=18.5)
                command("pause")
                paused = True
                display(is_paused=True, current_case="second", completed=1,
                        last_case="first", outcome="FAIL", remaining=18.5)

            if paused and not resumed:
                assert len(posts) == 2, "No successor may be sent while paused."
                if now == 119.0:
                    # The worker continues polling its outstanding validation.
                    # The receipt is stored durably even though dispatch is paused.
                    saved = _receipts(storage)
                    assert set(saved) == {"first", "second"}
                    assert saved["second"]["received_at"] == SECOND_RECEIVED
                    assert saved["second"]["next_eligible_at"] == PACING_DEADLINE
                    display(is_paused=True, current_case="second", completed=2,
                            last_case="second", outcome="PASS", remaining=10.0)
                    checked_receipt = True
                if now == resume_at:
                    assert checked_receipt
                    saved = _receipts(storage)
                    command("resume")
                    resumed = True
                    remaining = DURATION + max(0.0, PACING_DEADLINE - now)
                    display(is_paused=False, current_case="second", completed=2,
                            last_case="second", outcome="PASS", remaining=remaining)
                    assert _receipts(storage) == saved, "Resume must not rewrite the receipt."

        # The remote client never starts or advances a validation. The already
        # running service owns the loop; sleep merely moves the fake clock and
        # schedules requests made by the independent workstation.
        final = worker.run_campaign(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT,
            clock=lambda: now, sleep=sleep, poll_interval_seconds=0.5,
        )
        assert paused and resumed and checked_receipt
        third_sent = max(PACING_DEADLINE, resume_at)
        assert final["status"] == "COMPLETED"
        assert [(at, name) for at, name, _ in posts] == [
            (START, "first"), (SECOND_SENT, "second"), (third_sent, "third"),
        ]
        assert now == third_sent + DURATION
        view = display(is_paused=False, current_case="third", completed=3,
                       last_case="third", outcome="PASS", remaining=0.0)
        assert view["status"] == "COMPLETED"
        assert set(_receipts(storage)) == set(NAMES)
