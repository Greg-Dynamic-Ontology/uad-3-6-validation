"""IT-101R2S4: repeated reconciliation must be read-only.

Use the real HTTP and persistence boundaries with a disposable SQLite store.
Seed a completed validation, its original submission and an existing debit.
Only external identity verification is simulated, and new validation
execution is prohibited. No deployed host, GraphDB or payment service is used.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import secrets
import sqlite3
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient


ACCOUNT = "it101-r2s4-account"
VALIDATOR = "it101-r2s4-validator"
BILLER = "it101-r2s4-biller"
RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
PERMISSION = "reconcile_validation_request"
PACKAGE = "synthetic-completed.xml"
XML = "<MESSAGE>synthetic completed report</MESSAGE>"


def _snapshot(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return sha256("\n".join(db.iterdump()).encode("utf-8")).hexdigest()


def _completed_validation(db, request_key):
    timestamp = datetime.now(timezone.utc).isoformat()
    cycle, submission, attempt, result, run, lot = (str(uuid4()) for _ in range(6))
    db.execute(
        "INSERT INTO account_validation_cycles "
        "(validation_cycle_id, customer_account_id, state) VALUES (?, ?, ?)",
        (cycle, ACCOUNT, "passed-and-closed"),
    )
    db.execute(
        "INSERT INTO cv_cycles (cycle_id, document) VALUES (?, ?)",
        (cycle, json.dumps({
            "validation_cycle_id": cycle, "customer_account_id": ACCOUNT,
            "actor_id": VALIDATOR, "report_id": PACKAGE,
            "state": "passed-and-closed", "created_at": timestamp,
            "current_validation_result_id": result,
            "billable_validation_service_delivered": True,
        })),
    )
    db.execute(
        "INSERT INTO cv_requests (account_id, request_key, request_digest, cycle_id) "
        "VALUES (?, ?, ?, ?)",
        (ACCOUNT, request_key,
         sha256(PACKAGE.encode("utf-8") + b"\0" + XML.encode("utf-8")).hexdigest(),
         cycle),
    )
    db.execute(
        "INSERT INTO cv_submissions (submission_id, cycle_id, document, content) "
        "VALUES (?, ?, ?, ?)",
        (submission, cycle, json.dumps({
            "validation_submission_id": submission, "validation_cycle_id": cycle,
            "report_id": PACKAGE, "package_name": PACKAGE, "accepted_at": timestamp,
            "artifact_reference": f"sqlite:cv_submissions/{submission}",
            "integrity_digest": sha256(XML.encode("utf-8")).hexdigest(),
        }), XML.encode("utf-8")),
    )
    db.execute(
        "INSERT INTO cv_attempts (attempt_id, cycle_id, document) VALUES (?, ?, ?)",
        (attempt, cycle, json.dumps({
            "validation_attempt_id": attempt, "validation_cycle_id": cycle,
            "validation_submission_id": submission, "state": "completed",
            "started_at": timestamp,
        })),
    )
    db.execute(
        "INSERT INTO cv_results (result_id, cycle_id, run_id, document) VALUES (?, ?, ?, ?)",
        (result, cycle, run, json.dumps({
            "validation_result_id": result, "validation_cycle_id": cycle,
            "validation_submission_id": submission, "validation_attempt_id": attempt,
            "validation_run_id": run, "actionable": True, "passed": True,
            "findings": [], "completed_at": timestamp,
            "validation_run": {
                "run_id": run, "package_name": PACKAGE,
                "data_validation_stage": "COMPLETED",
            },
        })),
    )
    db.execute(
        "INSERT INTO cv_credit_lots (lot_id, account_id, payment_id, remaining) "
        "VALUES (?, ?, ?, ?)",
        (lot, ACCOUNT, "synthetic-payment", 2),
    )
    for event in (
        {"kind": "purchased_credits_issued", "lot_id": lot,
         "purchase_id": "synthetic-purchase", "quantity": 3},
        {"event_type": "validation_credit_consumed", "actor_id": VALIDATOR,
         "validation_credit_lot_id": lot, "validation_cycle_id": cycle,
         "quantity": 1},
    ):
        db.execute(
            "INSERT INTO cv_credit_history (document) VALUES (?)",
            (json.dumps({**event, "customer_account_id": ACCOUNT,
                         "effective_at": timestamp}),),
        )
    return cycle, run


def test_keep_reconciliation_read_only(tmp_path, monkeypatch):
    path = (tmp_path / "it101-r2s4.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import account_validation_cycles as cycle_api
    from app.api import customer_validation_entry as entry
    from app.services import account_cycle_validation as cycles

    store = CustomerValidationStore()
    assert store.path == path, "SETUP: use only the isolated test database."
    cycles.CycleStore(store).initialize()

    request_key = uuid4().hex
    bearer = secrets.token_urlsafe(32)
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (ACCOUNT, ACCOUNT, 1))
        for user, role in ((VALIDATOR, "validator"), (BILLER, "billing administrator")):
            db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                       (user, user, user, "13035550123", 1))
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                       (ACCOUNT, user, role, 1))
        cycle_id, run_id = _completed_validation(db, request_key)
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
        db.execute(
            "INSERT INTO qa_service_grants VALUES (?, ?, ?, ?, ?, 1)",
            (RUNNER, ACCOUNT, "qa", PERMISSION,
             sha256(bearer.encode("utf-8")).hexdigest()),
        )

    # The test header simulates a previously verified browser identity only.
    # Role, membership, account and QA-service authorization remain real.
    def verified_identity(request):
        identity = request.headers.get("X-IT101-Test-Identity")
        return {"id": identity} if identity in (VALIDATOR, BILLER) else None

    monkeypatch.setattr(entry, "_verified_identity", verified_identity)

    # Ordinary submission will retry the *already accepted* request.
    # Reconciliation itself must not even enter the submission workflow.
    original_submit = cycles.submit_new_cycle
    ordinary_submission = False
    submit_calls = []

    def observed_submit(**kwargs):
        submit_calls.append(kwargs["request_key"])
        assert ordinary_submission, "Reconciliation must not invoke submission."
        assert kwargs["request_key"] == request_key
        return original_submit(**kwargs)

    monkeypatch.setattr(cycle_api, "submit_new_cycle", observed_submit)
    monkeypatch.setattr(cycles, "submit_new_cycle", observed_submit)

    def no_new_validation(*args, **kwargs):
        raise AssertionError("This scenario must never execute a new validation.")

    monkeypatch.setattr(cycles.validation_service, "validate", no_new_validation)

    runner_headers = {"Authorization": "Bearer " + bearer}
    validator_headers = {"X-IT101-Test-Identity": VALIDATOR}
    biller_headers = {"X-IT101-Test-Identity": BILLER}
    app = FastAPI()
    app.state.configuration_file = cycle_api.ROOT / "config/configuration.ttl"
    app.include_router(entry.router)
    params = {"customer_account_id": ACCOUNT}
    payload = {"customer_account_id": ACCOUNT, "package_name": PACKAGE, "xml_text": XML}

    with TestClient(app, raise_server_exceptions=False) as client:
        def check_ordinary_authorization():
            nonlocal ordinary_submission
            ordinary_submission = True
            try:
                for headers, expected in (
                    (validator_headers, (201, 200, 403)),
                    (biller_headers, (403, 403, 200)),
                    (runner_headers, (401, 401, 401)),
                ):
                    submission = client.post(
                        "/validation-cycles", params=params, json=payload,
                        headers={**headers, "Idempotency-Key": request_key},
                    )
                    detail = client.get(
                        f"/validation-cycles/{cycle_id}", params=params, headers=headers,
                    )
                    billing = client.get("/credit-packages", params=params, headers=headers)
                    assert (submission.status_code, detail.status_code, billing.status_code) == expected, (
                        "Ordinary submission, result retrieval and billing "
                        "must keep their existing authorization requirements."
                    )
                    if expected[0] == 201:
                        assert submission.json() == {
                            "customer_account_id": ACCOUNT, "validation_cycle_id": cycle_id,
                        }
                        assert detail.json()["current_result"]["validation_run_id"] == run_id
                    if expected[2] == 200:
                        assert 'data-testid="available-credit-balance">2<' in billing.text
            finally:
                ordinary_submission = False

        # Establish the ordinary authorization controls before reconciliation.
        check_ordinary_authorization()
        assert submit_calls == [request_key]
        before = _snapshot(path)
        writes = []
        original_connection = CustomerValidationStore.connection

        def observe(action, table, column, database, trigger):
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                writes.append((action, table))
            return sqlite3.SQLITE_OK

        @contextmanager
        def observed_connection(adapter):
            assert adapter.path == path
            with original_connection(adapter) as db:
                db.set_authorizer(observe)
                try:
                    yield db
                finally:
                    db.set_authorizer(None)

        # Apply the write observer only during the reconciliation requests.
        with monkeypatch.context() as observation:
            observation.setattr(CustomerValidationStore, "connection", observed_connection)
            for _ in range(3):
                response = client.get(
                    f"/validation-cycles/by-request-key/{request_key}",
                    params=params, headers=runner_headers,
                )
                assert response.status_code == 200, (
                    "IT-101R2S4: an authorized repeated lookup must succeed."
                )
                assert response.json() == {
                    "customer_account_id": ACCOUNT,
                    "request_key": request_key,
                    "validation_cycle_id": cycle_id,
                }
                assert not writes, "Reconciliation must not attempt to change persisted records."
                assert submit_calls == [request_key], "Reconciliation must not submit a report."
                assert _snapshot(path) == before, (
                    "Reconciliation must preserve the cycle, submission, result, "
                    "credit lot, ledger and all account records."
                )

        # A reconciliation-only service grant must not open ordinary routes,
        # and existing human validator/billing access must still work.
        check_ordinary_authorization()
        assert submit_calls == [request_key, request_key]
        assert _snapshot(path) == before
