"""IT-100R18S3 — Protect remote controls.

Use the real worker's remote ASGI boundary, not a deployed server.
Authentication is supplied by a trusted test adapter, and grants are
evaluated for each requested run. Denial must disclose no protected state
and make no non-audit changes. The existing R18S2 audit table records
command, actor, UTC instant and outcome.

An authorized status GET stays read-only (R18S1). Attempts to inspect
without access are audited as "inspect"; unauthenticated attempts use
the non-person identity "UNAUTHENTICATED", not client-supplied claims.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import sqlite3

from fastapi.testclient import TestClient
import httpx
import pytest

from app import railway_worker


RUN = "it100-r18s3-protected-run"
OTHER = "it100-r18s3-other-run"
UNKNOWN = "it100-r18s3-absent-run"
ACCOUNT = "it100-r18s3-private-account"
CASE = "private-reviewed-case"
OPERATOR = "authorized-campaign-operator"
OUTSIDER = "operator-without-campaign-grant"
OTHER_OPERATOR = "operator-granted-another-run"
PERMISSION = "control_campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
ORIGIN = "https://campaign-control.invalid"
DELAY = 20.0


def _campaign_state(storage):
    """Snapshot the test-owned worker database, except its append-only audit."""
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        tables = db.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name != 'campaign_control_audit' "
            "ORDER BY name"
        ).fetchall()
        return tuple(
            (name, schema, tuple(db.execute(
                'SELECT * FROM "' + name.replace('"', '""') + '"'
            )))
            for name, schema in tables
        )


def _audit(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='campaign_control_audit'"
        ).fetchone() is None:
            return []
        return db.execute(
            "SELECT run_id, command, actor_id, occurred_at, outcome "
            "FROM campaign_control_audit ORDER BY audit_id"
        ).fetchall()


def _manifest(root):
    cases = []
    for name in (CASE, "unsent-successor"):
        xml = f"<MESSAGE><CASE>{name}</CASE></MESSAGE>".encode("utf-8")
        (root / f"{name}.xml").write_bytes(xml)
        cases.append({
            "case_id": name, "status": "READY",
            "xml_path": f"{name}.xml", "xml_digest": sha256(xml).hexdigest(),
            "expected_findings": [],
        })
    path = root / "manifest.json"
    path.write_text(json.dumps({
        "revision": "private-reviewed-revision", "cases": cases,
    }), encoding="utf-8")
    return path


def _result():
    return {
        "cycle": {
            "customer_account_id": ACCOUNT,
            "validation_cycle_id": "private-cycle",
            "current_validation_result_id": "private-result",
        },
        "submissions": [{
            "validation_submission_id": "private-submission",
            "package_name": f"{CASE}.xml",
        }],
        "current_result": {
            "validation_result_id": "private-result",
            "validation_submission_id": "private-submission",
            "validation_run": {
                "run_id": "private-host-run", "package_name": f"{CASE}.xml",
                "data_validation_stage": "COMPLETED",
                "passed": True, "findings": [],
            },
        },
    }


@pytest.mark.parametrize("command", ["inspect", "pause", "resume", "terminate"])
def test_protect_remote_controls(tmp_path, monkeypatch, command):
    root = tmp_path / "worker-volume"
    root.mkdir()
    manifest = _manifest(root)
    original_manifest = manifest.read_bytes()
    storage = (root / "worker.sqlite3").resolve()
    service_credential = secrets.token_urlsafe(32)
    operator_proof = secrets.token_urlsafe(32)
    outsider_proof = secrets.token_urlsafe(32)
    other_proof = secrets.token_urlsafe(32)
    now = 100.0
    host_requests = []

    def forbidden_network(*args, **kwargs):
        raise AssertionError("SETUP: no live HTTP network is permitted.")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden_network)

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + service_credential
        assert request.url.params.get("customer_account_id") == ACCOUNT
        assert request.headers.get("X-Test-Identity-Proof") is None
        route = str(request.url).split("?", 1)[0]
        host_requests.append((request.method, route))
        if request.method == "POST":
            assert route == ENDPOINT
            assert json.loads(request.content)["package_name"] == f"{CASE}.xml"
            assert request.headers.get("Idempotency-Key")
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": "private-cycle",
            })
        assert request.method == "GET" and route == ENDPOINT + "/private-cycle"
        return httpx.Response(200, json=_result())

    transport = httpx.MockTransport(host)
    worker = railway_worker.CampaignWorker(storage, service_credential, transport)
    worker.start_run(run_id=RUN, manifest_path=manifest, delay_seconds=DELAY)
    worker.start_run(run_id=OTHER, manifest_path=manifest, delay_seconds=DELAY)
    worker.advance_run(run_id=RUN, customer_account_id=ACCOUNT, now=100.0)
    received = worker.advance_run(run_id=RUN, customer_account_id=ACCOUNT, now=108.0)
    assert received["status"] == "RECEIVED"
    assert received["received_at"] == 108.0
    if command == "resume":
        # Denial must not lift an actual pause; establish it locally.
        worker.pause_run(run_id=RUN)
    assert host_requests == [("POST", ENDPOINT), ("GET", ENDPOINT + "/private-cycle")]

    identities = {
        operator_proof: OPERATOR, outsider_proof: OUTSIDER, other_proof: OTHER_OPERATOR,
    }
    grants = {(OPERATOR, RUN), (OTHER_OPERATOR, OTHER)}
    authorization_checks = []

    def authenticate(request):
        return identities.get(request.headers.get("X-Test-Identity-Proof"))

    def authorize(actor_id, run_id, permission):
        authorization_checks.append((actor_id, run_id, permission))
        return permission == PERMISSION and (actor_id, run_id) in grants

    def client_for(instance):
        app = railway_worker.create_campaign_control_app(
            worker=instance, authenticate=authenticate, authorize=authorize,
            clock=lambda: now, initial_duration_seconds=8.0,
        )
        return TestClient(app, base_url=ORIGIN)

    def headers(proof=None, *, foreign=False):
        result = {
            "Origin": "https://foreign.invalid" if foreign else ORIGIN,
            "Sec-Fetch-Site": "cross-site" if foreign else "same-origin",
            # Neither claimed actor nor role constitutes authentication.
            "X-Actor-ID": OPERATOR, "X-Campaign-Role": "administrator",
        }
        if proof is not None:
            result["X-Test-Identity-Proof"] = proof
        return result

    def invoke(client, run_id, proof=None, *, foreign=False):
        path = f"/campaigns/{run_id}"
        if command == "inspect":
            return client.get(path, headers=headers(proof, foreign=foreign))
        return client.post(
            f"{path}/{command}", headers=headers(proof, foreign=foreign),
            json={"actor_id": OPERATOR, "authorized": True, "permission": PERMISSION},
        )

    def authorized_view(client):
        response = client.get(f"/campaigns/{RUN}", headers=headers(operator_proof))
        assert response.status_code == 200, response.text
        return response.json()

    saved_requests = list(host_requests)
    expected_audit = []
    with client_for(worker) as client:
        before = _campaign_state(storage)
        now = 108.5
        initial = authorized_view(client)
        assert initial["completed_cases"] == 1 and initial["remaining_cases"] == 1
        assert initial["last_result"]["submission_id"] == "private-submission"
        assert initial["paused"] is (command == "resume")
        assert _campaign_state(storage) == before
        assert _audit(storage) == [], "Authorized monitoring must remain read-only."

        def deny(proof, actor, expected_status, *, foreign=False):
            nonlocal now
            comparisons = []
            # The status and body must not reveal whether a requested run exists.
            # For cross-origin denial, only exercise the operator's assigned run.
            for run_id in ((RUN,) if foreign else (RUN, UNKNOWN)):
                now += 0.5
                prior_checks = len(authorization_checks)
                response = invoke(client, run_id, proof, foreign=foreign)
                assert response.status_code == expected_status, (
                    f"IT-100R18S3: {command} must deny {actor}; "
                    f"got HTTP {response.status_code}."
                )
                assert authorization_checks[prior_checks:] == (
                    [] if actor == "UNAUTHENTICATED" else [(actor, run_id, PERMISSION)]
                )
                for forbidden in (
                    ACCOUNT, CASE, "private-cycle", "private-submission",
                    "private-reviewed-revision", service_credential, str(storage),
                ):
                    assert forbidden not in response.text, "Denied response disclosed campaign data."
                assert "last_result" not in response.text and "completed_cases" not in response.text
                assert _campaign_state(storage) == before, (
                    "IT-100R18S3: denial changed campaign state other than the audit."
                )
                assert host_requests == saved_requests
                expected_audit.append((run_id, command, actor, now, "DENIED"))
                comparisons.append((response.status_code, response.json()))
            assert all(item == comparisons[0] for item in comparisons), (
                "Denied response disclosed whether the run exists."
            )

        deny(None, "UNAUTHENTICATED", 401)
        deny(outsider_proof, OUTSIDER, 403)
        deny(other_proof, OTHER_OPERATOR, 403)
        # Access must be checked now, not inferred from previously successful use.
        grants.remove((OPERATOR, RUN))
        deny(operator_proof, OPERATOR, 403)
        grants.add((OPERATOR, RUN))
        if command != "inspect":
            deny(operator_proof, OPERATOR, 403, foreign=True)

        now += 0.5
        prior_checks = len(authorization_checks)
        response = invoke(client, RUN, operator_proof)
        assert authorization_checks[prior_checks:] == [(OPERATOR, RUN, PERMISSION)]
        assert response.status_code in (200, 202), response.text
        if command == "inspect":
            assert response.json()["last_result"]["submission_id"] == "private-submission"
            assert _campaign_state(storage) == before
        else:
            expected_audit.append((RUN, command, OPERATOR, now, "ACCEPTED"))
            view = authorized_view(client)
            if command in ("pause", "resume"):
                assert view["paused"] is (command == "pause")
            else:
                assert view["status"] == "TERMINATED"
                assert view["remaining_cases"] == 1
        assert host_requests == saved_requests

    assert _audit(storage) == expected_audit, (
        "IT-100R18S3: every denied access attempt and accepted command needs "
        "one durable audit entry with trusted actor, requested run, time and outcome."
    )
    # The audit is worker-owned persistent evidence, not browser-session state.
    restarted = railway_worker.CampaignWorker(storage, service_credential, transport)
    with client_for(restarted) as client:
        assert authorized_view(client)["completed_cases"] == 1
    assert _audit(storage) == expected_audit
    assert manifest.read_bytes() == original_manifest
    assert host_requests == saved_requests
