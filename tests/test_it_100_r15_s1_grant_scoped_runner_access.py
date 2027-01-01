"""IT-100R15S1: grant the QA deployment runner scoped submission/result access.

The existing IT-101 qa_service_grants registry is the authorization source.
Proposed additional grant permissions: submit_validation and
read_validation_result. Successful service operations are attributed in
entry_audit as qa_runner_submission_accepted and qa_runner_result_retrieved.

The actual CampaignWorker calls the actual host HTTP router through an
in-process bridge. Grant checks, acceptance, attribution, result retrieval,
finding comparison, timing and SQLite persistence are not mocked.
Only the appraisal engine/coverage and time are simulated. The fixture
provisions an ephemeral bearer credential and separate disposable stores.
No live QA host, GraphDB, WorkOS, or payment service is contacted.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import socket
import sqlite3
from threading import local
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx


ACCOUNT = "it100-r15s1-qa-account"
RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
INITIATOR = "it100-r15s1-human-operator"
CAMPAIGN = "it100-r15s1-campaign"
CASE = "synthetic-clean-case"
PACKAGE = "synthetic-clean-case.xml"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
PERMISSIONS = ("submit_validation", "read_validation_result")


def _isolate_network(monkeypatch):
    """Block connections except stdlib socketpair's internal loopback.

    On Windows, asyncio's in-process event loop may create a socketpair
    with a short-lived local TCP listener. That is not a request to any
    application or external service. Permit only the internal connection
    during the original socketpair call, in that same thread.
    """
    pairing = local()
    original_pair = socket.socketpair

    def internal_pair(*args, **kwargs):
        previous = getattr(pairing, "active", False)
        pairing.active = True
        try:
            return original_pair(*args, **kwargs)
        finally:
            pairing.active = previous

    def guard(original):
        def connect(sock, address):
            if (getattr(pairing, "active", False)
                    and isinstance(address, tuple)
                    and address[0] in ("127.0.0.1", "::1")):
                return original(sock, address)
            raise AssertionError("SETUP: this test must not use a live network.")

        return connect

    monkeypatch.setattr(socket, "socketpair", internal_pair)
    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex))


def test_grant_scoped_runner_access(tmp_path, monkeypatch):
    host_path = (tmp_path / "host-qa.sqlite3").resolve()
    volume = tmp_path / "worker-volume"
    volume.mkdir()
    worker_path = (volume / "worker.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(host_path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.setenv("UAD_CREDIT_CONSUMPTION_ORDER", "purchased_first")
    _isolate_network(monkeypatch)

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.models.validation import ValidationRun
    from app.railway_worker import CampaignWorker
    from app.services import account_cycle_validation as cycles

    store = CustomerValidationStore()
    assert store.path == host_path, "SETUP: only the disposable QA database may be used."
    assert worker_path != host_path
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    bearer = secrets.token_urlsafe(32)
    token_digest = sha256(bearer.encode("utf-8")).hexdigest()

    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)",
                   (ACCOUNT, "Synthetic QA campaign account"))
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, 1)",
                   (INITIATOR, "synthetic-operator-identity", "Synthetic QA operator",
                    "13035550123"))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)",
                   (ACCOUNT, INITIATOR))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 1)",
                   ("synthetic-qa-lot", ACCOUNT, "synthetic-qa-payment"))
        # Same durable grant structure established by IT-101R2S1. Provision
        # exactly the two operations needed by this ordinary campaign.
        db.execute("""
            CREATE TABLE IF NOT EXISTS qa_service_grants (
                service_identity TEXT NOT NULL,
                customer_account_id TEXT NOT NULL
                    REFERENCES entry_accounts(customer_account_id),
                environment TEXT NOT NULL,
                permission TEXT NOT NULL,
                token_sha256 TEXT NOT NULL,
                active INTEGER NOT NULL CHECK (active IN (0, 1)),
                PRIMARY KEY (
                    service_identity, customer_account_id, environment, permission
                )
            )
        """)
        db.executemany(
            "INSERT INTO qa_service_grants VALUES (?, ?, ?, ?, ?, 1)",
            [(RUNNER, ACCOUNT, "qa", permission, token_digest)
             for permission in PERMISSIONS],
        )
        assert not db.execute("SELECT 1 FROM entry_users WHERE user_account_id=?",
                              (RUNNER,)).fetchone()
    assert ledger.available_credits(ACCOUNT) == 1

    # The human configured the campaign, but has no browser session on
    # the worker. No human identity may substitute for the service grant.
    monkeypatch.setattr(entry, "_verified_identity", lambda request: None)
    xml = (
        f'<MESSAGE xmlns="{cycles.NAMESPACE}">'
        '<PROPERTY ValuationUseType="SubjectProperty"><ADDRESS>'
        '<AddressLineText>1 Synthetic Way</AddressLineText>'
        '</ADDRESS></PROPERTY></MESSAGE>'
    )
    (volume / PACKAGE).write_bytes(xml.encode("utf-8"))
    manifest = volume / "manifest.json"
    manifest.write_text(json.dumps({
        "revision": "it100-r15s1-reviewed-fixture",
        "initiated_by": INITIATOR,
        "cases": [{
            "case_id": CASE, "status": "READY", "xml_path": PACKAGE,
            "xml_digest": sha256(xml.encode("utf-8")).hexdigest(),
            "expected_findings": [],
        }],
    }), encoding="utf-8")

    schema_digest = sha256(b"synthetic-schema").hexdigest()
    rules_digest = sha256(b"synthetic-constraints").hexdigest()
    rule = "synthetic-rule"
    selected = {
        "schema": {"sha256": schema_digest, "version": "synthetic"},
        "constraint_sets": [{"source_sha256": rules_digest,
                             "evaluated_rule_ids": [rule]}],
        "evaluation_scope": {},
    }
    monkeypatch.setattr(cycles, "current_coverage", lambda: selected)
    engine_calls = []

    def validate(request):
        assert request.package_name == PACKAGE and request.xml_text == xml
        run_id = str(uuid4())
        engine_calls.append(run_id)
        return ValidationRun(
            run_id=run_id, package_name=PACKAGE,
            source_sha256=sha256(xml.encode("utf-8")).hexdigest(),
            investor_scope="both", summary={}, processing_status="completed",
            data_validation_stage="COMPLETED", passed=True, findings=[],
            schema={
                "schema_name": "synthetic-schema", "schema_version": "synthetic",
                "sha256": schema_digest, "well_formed": True, "schema_valid": True,
            },
            coverage={
                "source_rule_count": 1, "selected_rule_ids": [rule],
                "evaluated_rule_ids": [rule], "not_evaluated": [],
                "unselected_rule_ids": [], "complete": True,
                "constraint_set": {
                    "version": "synthetic", "source_document": "synthetic.xlsx",
                    "source_sheet": "synthetic", "sha256": rules_digest,
                },
            },
        )

    monkeypatch.setattr(cycles.validation_service, "validate", validate)
    app = FastAPI()
    app.state.configuration_file = cycles.ROOT / "config/configuration.ttl"
    app.include_router(entry.router, prefix="/uad-qa")

    now = 100.0
    sleeps = []
    exchanges = []
    accepted_cycle = None
    with TestClient(app, base_url="https://dynamicontology.com") as client:
        def host(request):
            nonlocal now, accepted_cycle
            # The transport forwards the actual request to the actual host
            # router. It never decides whether the credential is valid.
            assert request.headers.get("Authorization") == "Bearer " + bearer
            assert "cookie" not in request.headers
            assert request.url.params.get("customer_account_id") == ACCOUNT
            route = str(request.url).split("?", 1)[0]
            if request.method == "POST":
                assert route == ENDPOINT
                assert request.headers.get("Idempotency-Key")
                assert json.loads(request.content) == {
                    "customer_account_id": ACCOUNT,
                    "package_name": PACKAGE, "xml_text": xml,
                }
                elapsed = 3.0
            else:
                assert request.method == "GET"
                assert accepted_cycle and route == ENDPOINT + "/" + accepted_cycle
                assert not request.content
                elapsed = 2.0

            response = client.request(
                request.method, request.url.raw_path.decode("ascii"),
                headers=dict(request.headers), content=request.content,
            )
            exchanges.append((request.method, response.status_code))
            now += elapsed
            if request.method == "POST" and response.status_code == 201:
                accepted_cycle = response.json()["validation_cycle_id"]
            return httpx.Response(
                status_code=response.status_code, content=response.content,
                headers=response.headers,
            )

        worker = CampaignWorker(worker_path, bearer, httpx.MockTransport(host))
        worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=2.5)

        def sleep(seconds):
            nonlocal now
            assert seconds > 0
            sleeps.append(seconds)
            assert len(sleeps) < 10, "A single synthetic case must not poll indefinitely."
            now += seconds

        final = worker.run_campaign(
            run_id=CAMPAIGN, customer_account_id=ACCOUNT,
            clock=lambda: now, sleep=sleep, poll_interval_seconds=1.0,
        )

    assert exchanges and exchanges[0] == ("POST", 201), (
        "IT-100R15S1: an active account-scoped QA runner grant must authorize "
        f"submission with its bearer alone; observed {exchanges[:1]!r}."
    )
    assert exchanges == [("POST", 201), ("GET", 200)], (
        "IT-100R15S1: the authorized runner must retrieve its own accepted result."
    )
    assert final["status"] == "COMPLETED" and final["outcome"] == "PASS"
    assert final["validation_cycle_id"] == accepted_cycle
    assert len(engine_calls) == 1
    assert final["validation_run"]["run_id"] == engine_calls[0]
    assert final["expected_findings"] == final["observed_findings"] == []

    # Confirm independently retained campaign statistics, rather than just
    # trusting a successful response. The fake clock advances through 3s
    # submission, 1s polling wait, and 2s result delivery.
    with closing(sqlite3.connect(worker_path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        receipts = db.execute(
            "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
        ).fetchall()
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["case_id"] == CASE and receipt["cycle_id"] == accepted_cycle
    assert receipt["dispatched_at"] == 100.0 and receipt["received_at"] == 106.0
    assert receipt["duration_seconds"] == 6.0
    evidence = json.loads(receipt["result_json"])
    assert evidence["outcome"] == "PASS" and evidence["observed_findings"] == []
    report = worker.pilot_report(CAMPAIGN)
    assert report["status"] == "COMPLETE" and not report["missing_case_ids"]
    assert report["statistics"]["count"] == 1
    assert report["statistics"]["mean_seconds"] == 6.0
    assert worker.checkpoint(CAMPAIGN)["case_key"] == CASE

    # Attribute both host operations to the authenticated service identity,
    # not to the distinct human who configured the manifest.
    with closing(sqlite3.connect(host_path.as_uri() + "?mode=ro", uri=True)) as db:
        submissions = db.execute(
            "SELECT submission_id, document FROM cv_submissions WHERE cycle_id=?",
            (accepted_cycle,),
        ).fetchall()
        audit = db.execute(
            """SELECT event_type, customer_account_id, actor_id, effective_at
               FROM entry_audit WHERE customer_account_id=?
               AND event_type IN ('qa_runner_submission_accepted',
                                  'qa_runner_result_retrieved')
               ORDER BY event_id""",
            (ACCOUNT,),
        ).fetchall()
    assert len(submissions) == 1
    submission_id, document = submissions[0]
    record = json.loads(document)
    assert submission_id == evidence["submission_id"]
    assert record["actor_id"] == RUNNER and record["actor_type"] == "service"
    assert record["origin"] == "DEPLOYMENT_TEST"
    assert [row[:3] for row in audit] == [
        ("qa_runner_submission_accepted", ACCOUNT, RUNNER),
        ("qa_runner_result_retrieved", ACCOUNT, RUNNER),
    ], "IT-100R15S1: both host operations require service-identity audit records."
    assert all(row[3] and row[2] != INITIATOR for row in audit)
