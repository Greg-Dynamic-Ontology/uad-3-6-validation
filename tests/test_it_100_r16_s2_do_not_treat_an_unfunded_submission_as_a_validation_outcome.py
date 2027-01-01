"""IT-100R16S2: an unfunded case is blocked work, not a validation failure.

The real campaign worker communicates with the real host API through an
in-process transport. One synthetic credit funds the first case, then the
host authoritatively refuses the second with HTTP 402. No validation result
or debit exists for that refused request. Authorized synthetic replenishment
and an explicit resume of the existing run must allow it to finish.

Only disposable SQLite databases are used. The appraisal engine, clock and
external identity/provider boundaries are isolated; credit accounting,
authorization, HTTP routing and durable campaign progression are real.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import socket
import sqlite3
from threading import local
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx


ACCOUNT = "it100-r16s2-synthetic-qa"
OTHER_ACCOUNT = "it100-r16s2-unrelated"
RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
CAMPAIGN = "it100-r16s2-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
CASES = ("first", "second", "third")
DELAY = 2.5
MONEY_TABLES = (
    "account_invoices", "credit_purchases", "payment_credit_issuances",
    "credit_refunds", "credit_refund_events", "merchant_payouts",
    "merchant_payout_arrangements",
)
PROTECTED_TABLES = MONEY_TABLES + (
    "cv_credit_lots", "cv_credit_history", "cv_validation_entitlements",
    "cv_requests", "cv_cycles", "account_validation_cycles",
    "cv_submissions", "cv_attempts", "cv_results", "cv_pending_outcomes",
    "cv_pending_submissions",
)


def _isolate_network(monkeypatch):
    # Windows asyncio may use an internal TCP socketpair. Permit only the
    # original stdlib socketpair's own loopback in the calling thread.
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
            raise AssertionError("SETUP: no live network is permitted.")
        return connect

    monkeypatch.setattr(socket, "socketpair", internal_pair)
    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex))


def _snapshot(path, tables):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        result = {}
        for table in tables:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,),
            ).fetchone():
                result[table] = tuple(db.execute(f"SELECT * FROM {table} ORDER BY rowid"))
        return result


def _worker_evidence(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        claim = dict(db.execute(
            "SELECT * FROM campaign_outstanding WHERE run_id=?", (CAMPAIGN,),
        ).fetchone())
        receipts = {row["case_id"]: dict(row) for row in db.execute(
            "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
        )}
        return claim, receipts


def test_do_not_treat_an_unfunded_submission_as_a_validation_outcome(tmp_path, monkeypatch):
    host_path = (tmp_path / "host-qa.sqlite3").resolve()
    worker_path = (tmp_path / "worker.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(host_path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.setenv("UAD_CREDIT_CONSUMPTION_ORDER", "purchased_first")
    _isolate_network(monkeypatch)

    from app import main
    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.models.validation import ValidationRun
    from app.railway_worker import CampaignWorker
    from app.services import account_cycle_validation as cycles

    store = CustomerValidationStore()
    assert store.path == host_path and host_path != worker_path
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    bearer = secrets.token_urlsafe(32)
    digest = sha256(bearer.encode("utf-8")).hexdigest()
    with store.connection() as db:
        db.executemany("INSERT INTO entry_accounts VALUES (?, ?, 1)", [
            (ACCOUNT, "Synthetic QA account"),
            (OTHER_ACCOUNT, "Unrelated sentinel account"),
        ])
        db.executemany("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)", [
            ("qa-initial-lot", ACCOUNT, "synthetic-initial-funding", 1),
            ("unrelated-lot", OTHER_ACCOUNT, "unrelated-synthetic-funding", 7),
        ])
        db.execute("""
            CREATE TABLE IF NOT EXISTS qa_service_grants (
                service_identity TEXT NOT NULL,
                customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                environment TEXT NOT NULL,
                permission TEXT NOT NULL,
                token_sha256 TEXT NOT NULL,
                active INTEGER NOT NULL CHECK (active IN (0, 1)),
                PRIMARY KEY(service_identity, customer_account_id, environment, permission)
            )
        """)
        db.executemany("INSERT INTO qa_service_grants VALUES (?, ?, 'qa', ?, ?, 1)", [
            (RUNNER, ACCOUNT, permission, digest)
            for permission in ("submit_validation", "read_validation_result",
                               "reconcile_validation_request")
        ])

    # Constrain every subsequent SQLite connection to the two disposable
    # files, not another account database or a live deployment.
    actual_connect = sqlite3.connect
    writable = {str(host_path), str(worker_path)}
    readonly = {p.as_uri() + "?mode=ro" for p in (host_path, worker_path)}

    def isolated_connect(database, *args, **kwargs):
        name = str(database)
        if name not in writable and not (name in readonly and kwargs.get("uri") is True):
            raise AssertionError("SETUP: unexpected SQLite destination.")
        return actual_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", isolated_connect)
    money_before = _snapshot(host_path, MONEY_TABLES)
    assert ledger.available_credits(ACCOUNT) == 1
    assert ledger.available_credits(OTHER_ACCOUNT) == 7

    monkeypatch.setattr(entry, "_verified_identity", lambda request: None)
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    provider = Mock()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    monkeypatch.setattr(main.app.state, "_configured_checkout", provider, raising=False)

    # Distinct reviewed cases, each needing an ordinary billable new cycle.
    files = {}
    cases = []
    for index, name in enumerate(CASES, start=1):
        xml = (
            f'<MESSAGE xmlns="{cycles.NAMESPACE}">'
            '<PROPERTY ValuationUseType="SubjectProperty"><ADDRESS>'
            f'<AddressLineText>{index} Synthetic Way</AddressLineText>'
            '</ADDRESS></PROPERTY></MESSAGE>'
        )
        package = f"{name}.xml"
        files[package] = xml
        (tmp_path / package).write_bytes(xml.encode("utf-8"))
        cases.append({
            "case_id": name, "status": "READY", "xml_path": package,
            "xml_digest": sha256(xml.encode("utf-8")).hexdigest(),
            "expected_findings": [],
        })
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "revision": "it100-r16s2-reviewed-synthetic-suite", "cases": cases,
    }), encoding="utf-8")

    schema_digest = sha256(b"synthetic-schema").hexdigest()
    rules_digest = sha256(b"synthetic-constraints").hexdigest()
    rule = "synthetic-rule"
    coverage = {
        "schema": {"sha256": schema_digest, "version": "synthetic"},
        "constraint_sets": [{"source_sha256": rules_digest, "evaluated_rule_ids": [rule]}],
        "evaluation_scope": {},
    }
    monkeypatch.setattr(cycles, "current_coverage", lambda: coverage)
    engine_calls = []

    def validate(request):
        assert request.xml_text == files[request.package_name]
        engine_calls.append(request.package_name)
        return ValidationRun(
            run_id=str(uuid4()), package_name=request.package_name,
            source_sha256=sha256(request.xml_text.encode("utf-8")).hexdigest(),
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
    posts = []
    exchanges = []
    now = 100.0
    sleeps = []
    refusals = []

    def sleep(seconds):
        nonlocal now
        assert seconds > 0
        sleeps.append(seconds)
        assert len(sleeps) < 100, "The campaign must stop or finish, not poll forever."
        now += seconds

    # No application lifespan or actual deployment.
    with closing(TestClient(main.app, base_url="https://dynamicontology.com",
                            root_path="/uad-qa", follow_redirects=False)) as client:
        def host(request):
            route = str(request.url).split("?", 1)[0]
            assert route == ENDPOINT or route.startswith(ENDPOINT + "/")
            if request.headers.get("Authorization") != "Bearer " + bearer:
                raise AssertionError("The QA service credential is required.")
            assert request.url.params.get("customer_account_id") == ACCOUNT
            before = None
            if request.method == "POST":
                assert route == ENDPOINT
                payload = json.loads(request.content)
                package = payload["package_name"]
                assert payload["xml_text"] == files[package]
                key = request.headers.get("Idempotency-Key")
                assert key
                if ledger.available_credits(ACCOUNT) == 0:
                    before = _snapshot(host_path, PROTECTED_TABLES)
            else:
                assert request.method == "GET"
                assert not request.content

            response = client.request(
                request.method, request.url.raw_path.decode("ascii"),
                headers=dict(request.headers), content=request.content,
            )
            exchanges.append((request.method, route, response.status_code))
            if request.method == "POST":
                posts.append((package, key, response.status_code))
                if response.status_code == 402:
                    assert before is not None
                    assert _snapshot(host_path, PROTECTED_TABLES) == before, (
                        "A refused request must not create acceptance, charge or result evidence."
                    )
                    refusals.append(package)
            return httpx.Response(response.status_code, content=response.content,
                                  headers=response.headers)

        transport = httpx.MockTransport(host)
        worker = CampaignWorker(worker_path, bearer, transport)
        worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

        def run(instance):
            return instance.run_campaign(
                run_id=CAMPAIGN, customer_account_id=ACCOUNT,
                clock=lambda: now, sleep=sleep, poll_interval_seconds=1.0,
            )

        blocked = run(worker)
        assert [(package, code) for package, _, code in posts] == [
            ("first.xml", 201), ("second.xml", 402),
        ], "SETUP: exercise an actual host-side credit refusal after one paid case."
        assert blocked["status"] == "BLOCKED" and blocked["case_id"] == "second"
        assert blocked["received_at"] is None and blocked["next_eligible_at"] is None
        assert "outcome" not in blocked and "validation_run" not in blocked
        assert "validation_cycle_id" not in blocked
        assert engine_calls == ["first.xml"] and refusals == ["second.xml"]
        assert ledger.available_credits(ACCOUNT) == 0
        assert ledger.available_credits(OTHER_ACCOUNT) == 7
        assert _snapshot(host_path, MONEY_TABLES) == money_before
        assert provider.mock_calls == []

        claim, receipts = _worker_evidence(worker_path)
        assert claim["cycle_id"] is None and claim["result_json"] is None
        assert claim["request_key"] == posts[-1][1]
        assert set(receipts) == {"first"}
        assert json.loads(receipts["first"]["result_json"])["outcome"] == "PASS"
        checkpoint = worker.checkpoint(CAMPAIGN)
        assert checkpoint["case_key"] == "first"
        report = worker.pilot_report(CAMPAIGN)
        assert report["status"] == "INCOMPLETE"
        assert report["statistics"]["count"] == 1
        assert report["missing_case_ids"] == ["second", "third"]
        progress = worker.estimate_progress(
            run_id=CAMPAIGN, now=now, initial_duration_seconds=1.0)
        assert (progress["completed_cases"], progress["remaining_cases"]) == (1, 2)
        original_debit = _snapshot(host_path, ("cv_credit_history",))["cv_credit_history"]
        assert len(original_debit) == 1
        original_event = json.loads(original_debit[0][1])
        assert original_event["event_type"] == "validation_credit_consumed"
        assert original_event["actor_id"] == RUNNER and original_event["quantity"] == 1

        # Waiting or restarting is not permission to retry an unfunded
        # request, poll a nonexistent validation, or send the next case.
        requests_before = tuple(exchanges)
        frozen_host = _snapshot(host_path, PROTECTED_TABLES)
        restarted = CampaignWorker(worker_path, bearer, transport)
        now += 3600.0
        assert run(restarted)["status"] == "BLOCKED"
        assert tuple(exchanges) == requests_before
        assert _worker_evidence(worker_path) == (claim, receipts)
        assert _snapshot(host_path, PROTECTED_TABLES) == frozen_host

        # Simulate an authorized QA administrator replenishing only the
        # synthetic account. Never ask the worker to buy credits.
        with store.connection() as db:
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 2)",
                       ("qa-refill-lot", ACCOUNT, "authorized-synthetic-replenishment"))
        assert ledger.available_credits(ACCOUNT) == 2
        assert tuple(exchanges) == requests_before

        # Explicit operator action resumes the same campaign and outstanding
        # case. Reuse the durable request key, whose refusal was authoritative.
        restarted.resume_run(run_id=CAMPAIGN)
        final = run(restarted)
        assert final["status"] == "COMPLETED", (
            "IT-100R16S2: after authorized synthetic QA replenishment and "
            "explicit resume, the existing blocked case must be processed; "
            f"observed {final['status']}."
        )
        assert "credit" in blocked.get("reason", "").lower(), (
            "The block must identify credit replenishment, not a validation or constraint failure."
        )
        assert [(package, code) for package, _, code in posts] == [
            ("first.xml", 201), ("second.xml", 402),
            ("second.xml", 201), ("third.xml", 201),
        ]
        assert posts[1][1] == posts[2][1], "Retry the original refused request identity."
        assert engine_calls == ["first.xml", "second.xml", "third.xml"]
        _, completed = _worker_evidence(worker_path)
        assert set(completed) == set(CASES)
        assert completed["first"] == receipts["first"]
        assert all(json.loads(record["result_json"])["outcome"] == "PASS"
                   for record in completed.values())
        assert restarted.pilot_report(CAMPAIGN)["statistics"]["count"] == 3

    assert ledger.available_credits(ACCOUNT) == 0
    assert ledger.available_credits(OTHER_ACCOUNT) == 7
    events = _snapshot(host_path, ("cv_credit_history",))["cv_credit_history"]
    assert events[:1] == original_debit
    assert len(events) == 3
    debits = [json.loads(row[1]) for row in events]
    assert all(event["event_type"] == "validation_credit_consumed"
               and event["quantity"] == 1 and event["actor_id"] == RUNNER
               and event["customer_account_id"] == ACCOUNT for event in debits)
    assert [event["validation_credit_lot_id"] for event in debits] == [
        "qa-initial-lot", "qa-refill-lot", "qa-refill-lot",
    ]
    assert _snapshot(host_path, MONEY_TABLES) == money_before
    assert provider.mock_calls == []
