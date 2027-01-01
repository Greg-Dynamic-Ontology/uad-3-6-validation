"""IT-100R16S1: exercise the normal credit lifecycle in QA.

A single synthetic credit funds a new appraisal. A same-appraisal revision
uses the original IT-87 allowance even if the first result passed and closed
its cycle (IT-87R2S1). Verify the authoritative ledger, not just HTTP status.

Only synthetic QA and production-sentinel SQLite databases are used. The
actual runner's deployment-variable contract and host API are exercised
without a deployment, network, Stripe credentials, or real appraisal engine.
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
import pytest


RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
ACCOUNT = "it100-r16s1-synthetic-account"
LOT = "it100-r16s1-qa-credit-lot"
PACKAGE = "it100-r16s1-synthetic-report.xml"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
MONEY_TABLES = (
    "account_invoices", "credit_purchases", "payment_credit_issuances",
    "credit_refunds", "credit_refund_events", "merchant_payouts",
    "merchant_payout_arrangements",
)


def _isolate_network(monkeypatch):
    # Permit Windows asyncio's internal TCP socketpair only during the
    # original stdlib socketpair call in that same thread.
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


def _snapshot(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return sha256("\n".join(db.iterdump()).encode("utf-8")).hexdigest()


def _financial_records(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        result = {}
        for table in MONEY_TABLES:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,),
            ).fetchone():
                result[table] = tuple(db.execute(f"SELECT * FROM {table} ORDER BY rowid"))
        return result


def _debits_and_balance(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        history = tuple(db.execute(
            "SELECT event_id, document FROM cv_credit_history ORDER BY event_id"
        ))
        balance = tuple(db.execute(
            "SELECT lot_id, account_id, payment_id, remaining FROM cv_credit_lots ORDER BY lot_id"
        ))
        return history, balance


def _seed_production_sentinel(store):
    """Pre-existing financial records in a disposable, separate database."""
    with store.connection() as db:
        # Deliberately share the account identifier across deployments.
        db.execute("INSERT INTO entry_accounts VALUES (?, 'Production sentinel', 1)", (ACCOUNT,))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 37)",
                   ("production-sentinel-lot", ACCOUNT, "production-sentinel-payment"))
        db.execute("INSERT INTO account_invoices VALUES (?, ?, 50000, 'USD')",
                   ("production-sentinel-invoice", ACCOUNT))
        db.execute("""
            CREATE TABLE IF NOT EXISTS credit_refunds (
                account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                request_key TEXT NOT NULL, document TEXT NOT NULL,
                PRIMARY KEY(account_id, request_key))
        """)
        db.execute("INSERT INTO credit_refunds VALUES (?, ?, ?)", (
            ACCOUNT, "production-sentinel-refund",
            json.dumps({"status": "completed", "amount_cents": 500}),
        ))
        db.execute("""
            CREATE TABLE IF NOT EXISTS merchant_payouts (
                environment TEXT NOT NULL, merchant TEXT NOT NULL,
                payout_id TEXT NOT NULL, document TEXT NOT NULL,
                PRIMARY KEY(environment, merchant, payout_id))
        """)
        db.execute("INSERT INTO merchant_payouts VALUES ('production', ?, ?, ?)", (
            "production-sentinel-merchant", "production-sentinel-payout",
            json.dumps({"payout_status": "paid", "payout_cents": 49000, "currency": "USD"}),
        ))


@pytest.mark.parametrize("initial_passes", [False, True], ids=[
    "open-cycle-correction", "passed-cycle-covered-successor",
])
def test_exercise_the_ordinary_credit_lifecycle_with_synthetic_qa_credits(
    tmp_path, monkeypatch, initial_passes,
):
    qa_path = (tmp_path / "host-qa.sqlite3").resolve()
    production_path = (tmp_path / "production-sentinel.sqlite3").resolve()
    worker_path = (tmp_path / "worker-volume.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(qa_path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.setenv("UAD_CREDIT_CONSUMPTION_ORDER", "purchased_first")
    _isolate_network(monkeypatch)

    from app import main
    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.models.validation import ValidationRun
    from app.railway_worker import redeploy_test_worker
    from app.services import account_cycle_validation as cycles

    qa = CustomerValidationStore()
    assert qa.path == qa_path, "SETUP: only the disposable QA database may be used."
    assert len({qa_path, production_path, worker_path}) == 3
    ledger = cycles.CycleStore(qa)
    ledger.initialize()
    production = CustomerValidationStore(production_path)
    cycles.CycleStore(production).initialize()
    _seed_production_sentinel(production)

    # The secret is generated in memory; only its digest goes into the
    # grant registry. No real payment or live checkout funds the QA lot.
    bearer = secrets.token_urlsafe(32)
    digest = sha256(bearer.encode("utf-8")).hexdigest()
    with qa.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, 'Synthetic QA account', 1)",
                   (ACCOUNT,))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 1)",
                   (LOT, ACCOUNT, "synthetic-qa-funding"))
        db.execute("""
            CREATE TABLE IF NOT EXISTS qa_service_grants (
                service_identity TEXT NOT NULL,
                customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                environment TEXT NOT NULL,
                permission TEXT NOT NULL,
                token_sha256 TEXT NOT NULL,
                active INTEGER NOT NULL CHECK (active IN (0, 1)),
                PRIMARY KEY(service_identity, customer_account_id, environment, permission))
        """)
        db.executemany("INSERT INTO qa_service_grants VALUES (?, ?, 'qa', ?, ?, 1)", [
            (RUNNER, ACCOUNT, permission, digest)
            for permission in ("submit_validation", "read_validation_result")
        ])

    with closing(sqlite3.connect(worker_path)):
        pass

    # All subsequent SQLite access must be confined to the two designated
    # writable test stores; the production sentinel is read-only.
    real_connect = sqlite3.connect
    permitted = {str(qa_path), str(worker_path)}
    readonly = {p.as_uri() + "?mode=ro" for p in (qa_path, worker_path, production_path)}

    def isolated_connect(database, *args, **kwargs):
        name = str(database)
        if name not in permitted and not (name in readonly and kwargs.get("uri") is True):
            raise AssertionError("SETUP: unexpected SQLite destination.")
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", isolated_connect)

    production_before = _snapshot(production_path)
    money_before = _financial_records(qa_path)
    assert ledger.available_credits(ACCOUNT) == 1
    assert _debits_and_balance(qa_path)[0] == ()

    monkeypatch.setattr(entry, "_verified_identity", lambda request: None)
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    provider = Mock()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    monkeypatch.setattr(main.app.state, "_configured_checkout", provider, raising=False)

    first_xml = (
        f'<MESSAGE xmlns="{cycles.NAMESPACE}">'
        '<PROPERTY ValuationUseType="SubjectProperty"><ADDRESS>'
        '<AddressLineText>42 Synthetic Way</AddressLineText>'
        '</ADDRESS></PROPERTY></MESSAGE>'
    )
    revision_xml = first_xml + "\n<!-- reviewed same-appraisal revision -->"
    schema_digest = sha256(b"synthetic-schema").hexdigest()
    rules_digest = sha256(b"synthetic-constraints").hexdigest()
    rule = "synthetic-rule"
    selected = {
        "schema": {"sha256": schema_digest, "version": "synthetic"},
        "constraint_sets": [{"source_sha256": rules_digest, "evaluated_rule_ids": [rule]}],
        "evaluation_scope": {},
    }
    monkeypatch.setattr(cycles, "current_coverage", lambda: selected)
    engine_calls = []

    def validate(request):
        assert request.package_name == PACKAGE
        assert request.xml_text in (first_xml, revision_xml)
        passed = initial_passes or request.xml_text == revision_xml
        run_id = str(uuid4())
        engine_calls.append((run_id, sha256(request.xml_text.encode("utf-8")).hexdigest()))
        findings = [] if passed else [{
            "finding_id": "synthetic-correction-needed", "severity": "error",
            "investor": "both", "rule_type": "appendix_h", "rule_id": rule,
            "finding": "Synthetic report requires a correction.",
        }]
        return ValidationRun(
            run_id=run_id, package_name=PACKAGE, source_sha256=engine_calls[-1][1],
            investor_scope="both", summary={"error": len(findings)},
            processing_status="completed", data_validation_stage="COMPLETED",
            passed=passed, findings=findings,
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

    # Test the real deployment adapter's variables, not a locally created
    # dictionary pretending to describe the worker. Record names only.
    deployment_calls = []

    def deploy(*, target, storage_path, variables):
        assert target == "worker" and storage_path == worker_path
        assert variables["UAD_DEPLOYMENT_ENVIRONMENT"] == "qa"
        assert variables["UAD_WORKER_IDENTITY"] == RUNNER
        if variables.get("UAD_WORKER_TOKEN") != bearer:
            raise AssertionError("The worker must receive its scoped service credential.")
        deployment_calls.append(set(variables))
        return True

    # No application lifespan: no GraphDB, payment or actual host startup.
    with closing(TestClient(main.app, base_url="https://dynamicontology.com",
                            root_path="/uad-qa", follow_redirects=False)) as client:
        def host(request):
            url = str(request.url).split("?", 1)[0]
            assert url == ENDPOINT or url.startswith(ENDPOINT + "/")
            if request.headers.get("Authorization") != "Bearer " + bearer:
                raise AssertionError("The runner must use its scoped service credential.")
            assert request.url.params.get("customer_account_id") == ACCOUNT
            response = client.request(
                request.method, request.url.raw_path.decode("ascii"),
                headers=dict(request.headers), content=request.content,
            )
            return httpx.Response(response.status_code, content=response.content,
                                  headers=response.headers)

        worker = redeploy_test_worker(
            actor="synthetic-release-operator", authorized=True, storage_path=worker_path,
            identity=RUNNER, qa_token=bearer, deploy=deploy,
            transport=httpx.MockTransport(host),
        )
        assert deployment_calls == [{
            "UAD_DEPLOYMENT_ENVIRONMENT", "UAD_WORKER_IDENTITY", "UAD_WORKER_TOKEN",
        }], "The worker's deployment must not receive live Stripe credentials."

        original = worker.run_hosted_case(
            case_id="original", customer_account_id=ACCOUNT,
            package_name=PACKAGE, xml_text=first_xml,
        )
        assert "validation_cycle_id" in original, "SETUP: the funded new cycle must succeed."
        first_cycle = original["validation_cycle_id"]
        assert original["validation_run"]["passed"] is initial_passes
        original_detail = ledger.detail(first_cycle, ACCOUNT)
        original_result = original_detail["current_result"]
        assert original_result["actionable"] is True
        assert original_detail["cycle"]["state"] == (
            "passed-and-closed" if initial_passes else "open"
        )
        allowance = original_detail["entitlement"]
        assert allowance["completed_count"] == 1
        assert allowance["remaining_included_validations"] == 10
        assert ledger.available_credits(ACCOUNT) == 0

        after_first = _debits_and_balance(qa_path)
        (event_id, document), = after_first[0]
        debit = json.loads(document)
        assert debit["event_type"] == "validation_credit_consumed"
        assert debit["customer_account_id"] == ACCOUNT and debit["actor_id"] == RUNNER
        assert debit["validation_credit_lot_id"] == LOT and debit["quantity"] == 1
        assert debit["validation_cycle_id"] == first_cycle
        assert after_first[1] == ((LOT, ACCOUNT, "synthetic-qa-funding", 0),)

        # Same service identity and public, explicitly linked host route.
        # A new paid submission, or an arbitrary client-selected entitlement,
        # is not a substitute for the existing covered revision.
        headers = {"Authorization": "Bearer " + bearer, "Idempotency-Key": uuid4().hex}
        params = {"customer_account_id": ACCOUNT}
        response = client.post(
            f"/validation-cycles/{first_cycle}/resubmit", params=params, headers=headers,
            json={**params, "package_name": PACKAGE, "xml_text": revision_xml},
        )

        assert _snapshot(production_path) == production_before
        assert _financial_records(qa_path) == money_before
        assert provider.mock_calls == []
        assert response.status_code == 201, (
            "IT-100R16S1: a covered same-appraisal resubmission must succeed "
            f"without a second credit, including after a passing cycle closes; "
            f"observed HTTP {response.status_code}."
        )
        revision_cycle = response.json()["validation_cycle_id"]
        assert response.json()["customer_account_id"] == ACCOUNT
        if initial_passes:
            assert revision_cycle != first_cycle, "A closed cycle must retain its result."
        else:
            assert revision_cycle == first_cycle, "Correct the original open cycle."

        received = client.get(f"/validation-cycles/{revision_cycle}", params=params, headers=headers)
        assert received.status_code == 200
        revised = received.json()["current_result"]
        assert revised["actionable"] and revised["passed"]
        assert revised["validation_run"]["source_sha256"] == sha256(
            revision_xml.encode("utf-8")).hexdigest()
        assert all(revised[field] != original_result[field] for field in (
            "validation_submission_id", "validation_attempt_id",
            "validation_result_id", "validation_run_id",
        ))

    successor = ledger.detail(revision_cycle, ACCOUNT)
    assert successor["entitlement"]["entitlement_id"] == allowance["entitlement_id"]
    assert successor["entitlement"]["completed_count"] == 2
    assert successor["entitlement"]["remaining_included_validations"] == 9
    if initial_passes:
        assert ledger.detail(first_cycle, ACCOUNT)["current_result"] == original_result
    assert len(engine_calls) == 2
    assert ledger.available_credits(ACCOUNT) == 0
    assert _debits_and_balance(qa_path) == after_first, (
        "IT-100R16S1: exactly the original synthetic debit must remain; "
        "the covered resubmission adds no debit, purchase or refund."
    )
    assert _financial_records(qa_path) == money_before
    assert _snapshot(production_path) == production_before
    assert provider.mock_calls == []
