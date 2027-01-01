"""IT-101R2S2: deny unauthorized reconciliation without changing state.

Use the real HTTP router and a disposable SQLite database. Provision the
same synthetic QA grant as IT-101R2S1. No real service credential, hosted
environment, customer data or validation engine is used.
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
import pytest


RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
PERMISSION = "reconcile_validation_request"
ASSIGNED_ACCOUNT = "it101-r2s2-assigned"
OTHER_ACCOUNT = "it101-r2s2-other"
PROTECTED_TABLES = {
    "cv_requests",
    "account_validation_cycles",
    "cv_cycles",
    "cv_submissions",
    "cv_attempts",
    "cv_results",
}


def _snapshot(path):
    """Check all persisted records, including account and credit histories."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return sha256("\n".join(db.iterdump()).encode("utf-8")).hexdigest()


def _accepted_record(db, account):
    cycle_id = str(uuid4())
    request_key = uuid4().hex
    timestamp = datetime.now(timezone.utc).isoformat()
    lot_id = str(uuid4())
    db.execute(
        "INSERT INTO account_validation_cycles "
        "(validation_cycle_id, customer_account_id, state) VALUES (?, ?, ?)",
        (cycle_id, account, "passed-and-closed"),
    )
    run_id = str(uuid4())
    result_id = str(uuid4())
    db.execute(
        "INSERT INTO cv_cycles (cycle_id, document) VALUES (?, ?)",
        (cycle_id, json.dumps({
            "validation_cycle_id": cycle_id,
            "customer_account_id": account,
            "actor_id": RUNNER,
            "report_id": "synthetic-report.xml",
            "state": "passed-and-closed",
            "created_at": timestamp,
            "current_validation_result_id": result_id,
            "billable_validation_service_delivered": True,
        })),
    )
    db.execute(
        "INSERT INTO cv_requests (account_id, request_key, request_digest, cycle_id) "
        "VALUES (?, ?, ?, ?)",
        (account, request_key,
         sha256(b"synthetic-report.xml\0<MESSAGE/>").hexdigest(), cycle_id),
    )
    db.execute(
        "INSERT INTO cv_results (result_id, cycle_id, run_id, document) "
        "VALUES (?, ?, ?, ?)",
        (result_id, cycle_id, run_id, json.dumps({
            "validation_result_id": result_id,
            "validation_cycle_id": cycle_id,
            "validation_run_id": run_id,
            "passed": True,
            "findings": [],
            "completed_at": timestamp,
            "validation_run": {"run_id": run_id, "data_validation_stage": "COMPLETED"},
        })),
    )
    # Represent a previously charged validation, with credits still available.
    db.execute(
        "INSERT INTO cv_credit_lots (lot_id, account_id, payment_id, remaining) "
        "VALUES (?, ?, ?, ?)",
        (lot_id, account, "synthetic-payment-" + account, 2),
    )
    db.execute(
        "INSERT INTO cv_credit_history (document) VALUES (?)",
        (json.dumps({
            "event_type": "validation_credit_consumed",
            "customer_account_id": account,
            "actor_id": RUNNER,
            "validation_credit_lot_id": lot_id,
            "validation_cycle_id": cycle_id,
            "quantity": 1,
            "effective_at": timestamp,
        }),),
    )
    return request_key, cycle_id


@pytest.mark.parametrize(
    "actor",
    ["unauthenticated", "revoked-grant", "other-account", "production"],
)
def test_deny_unauthorized_reconciliation(tmp_path, monkeypatch, actor):
    path = (tmp_path / "it101-r2s2.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.services.account_cycle_validation import CycleStore

    store = CustomerValidationStore()
    assert store.path == path, "SETUP: use only the isolated test database."
    CycleStore(store).initialize()
    bearer = secrets.token_urlsafe(32)
    digest = sha256(bearer.encode("utf-8")).hexdigest()

    with store.connection() as db:
        for account in (ASSIGNED_ACCOUNT, OTHER_ACCOUNT):
            db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                       (account, account, 1))
        own_key, own_cycle = _accepted_record(db, ASSIGNED_ACCOUNT)
        other_key, other_cycle = _accepted_record(db, OTHER_ACCOUNT)
        assert own_cycle != other_cycle and own_key != other_key

        # The fixture supplies the proposed QA registry, not a deployment
        # migration. In production, even a matching grant must not work.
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
            "INSERT INTO qa_service_grants "
            "(service_identity, customer_account_id, environment, permission, "
            "token_sha256, active) VALUES (?, ?, ?, ?, ?, 1)",
            (RUNNER, ASSIGNED_ACCOUNT, "qa", PERMISSION, digest),
        )

    # No human identity or WorkOS call. Actual service authorization runs.
    monkeypatch.setattr(entry, "_verified_identity", lambda request: None)
    app = FastAPI()
    app.include_router(entry.router)

    protected_reads = []
    original_connection = CustomerValidationStore.connection

    def observe(action, table, column, database, trigger):
        if action == sqlite3.SQLITE_READ and table in PROTECTED_TABLES:
            protected_reads.append(table)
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

    monkeypatch.setattr(CustomerValidationStore, "connection", observed_connection)

    with TestClient(app, raise_server_exceptions=False) as client:
        def lookup(account, key, credential):
            headers = (
                {} if credential is None
                else {"Authorization": "Bearer " + credential}
            )
            return client.get(
                f"/validation-cycles/by-request-key/{key}",
                params={"customer_account_id": account},
                headers=headers,
            )

        # Prove that the same credential and account are initially authorized.
        positive = lookup(ASSIGNED_ACCOUNT, own_key, bearer)
        assert positive.status_code == 200, "SETUP: the active QA grant must work."
        assert positive.json() == {
            "customer_account_id": ASSIGNED_ACCOUNT,
            "request_key": own_key,
            "validation_cycle_id": own_cycle,
        }
        assert "cv_requests" in protected_reads, "SETUP: read observer must work."

        account, accepted_key, credential = ASSIGNED_ACCOUNT, own_key, bearer
        if actor == "unauthenticated":
            credential = None
        elif actor == "revoked-grant":
            with original_connection(store) as db:
                revoked = db.execute(
                    "UPDATE qa_service_grants SET active=0 "
                    "WHERE service_identity=? AND customer_account_id=? "
                    "AND environment=? AND permission=?",
                    (RUNNER, ASSIGNED_ACCOUNT, "qa", PERMISSION),
                )
                assert revoked.rowcount == 1
        elif actor == "other-account":
            account, accepted_key = OTHER_ACCOUNT, other_key
        else:
            # Simulate production server configuration, not a live host.
            # Retain the matching QA grant to prove the environment check.
            monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")

        protected_reads.clear()
        before = _snapshot(path)
        absent_key = uuid4().hex
        assert absent_key not in {own_key, other_key}

        # An attacker must not distinguish an accepted key from a missing key.
        denied = lookup(account, accepted_key, credential)
        missing = lookup(account, absent_key, credential)
        for response in (denied, missing):
            assert response.status_code in (401, 403), (
                f"IT-101R2S2: {actor} must receive HTTP 401 or 403; "
                f"got HTTP {response.status_code}."
            )
            body = response.json()
            assert set(body) == {"detail"}, "No protected identifiers may be returned."
            detail = body["detail"]
            assert isinstance(detail, str) and detail.strip()
            for identifier in (own_key, other_key, own_cycle, other_cycle):
                assert identifier not in detail, "Denial must not disclose protected identifiers."

        assert denied.status_code == missing.status_code
        assert denied.json() == missing.json(), "Denial must not reveal whether a key exists."
        assert not protected_reads, (
            "IT-101R2S2: unauthorized callers must be denied before reading "
            "protected request or cycle evidence."
        )
        assert _snapshot(path) == before, (
            "IT-101R2S2: denied reconciliation must leave validation, credit "
            "and account state unchanged."
        )
