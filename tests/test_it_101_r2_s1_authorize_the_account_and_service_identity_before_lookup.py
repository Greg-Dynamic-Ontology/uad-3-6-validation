"""IT-101R2S1: authenticate the QA runner and authorize its account first.

Proposed host grant contract: an independent qa_service_grants registry
binds the runner identity, QA environment, account, reconciliation
permission, active status and SHA-256 digest of its bearer credential.

The fixture provisions only its disposable test database. The actual
host router must authenticate and authorize the bearer; no human WorkOS
identity, production service, real credential or live network is used.
"""
from contextlib import contextmanager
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
ASSIGNED_ACCOUNT = "it101-r2s1-assigned"
OTHER_ACCOUNT = "it101-r2s1-other"


def _accepted_record(db, account):
    """Provision an authoritative accepted-request record in the test store."""
    cycle_id = str(uuid4())
    request_key = uuid4().hex
    db.execute(
        "INSERT INTO account_validation_cycles "
        "(validation_cycle_id, customer_account_id, state) VALUES (?, ?, ?)",
        (cycle_id, account, "pending"),
    )
    db.execute(
        "INSERT INTO cv_cycles (cycle_id, document) VALUES (?, ?)",
        (cycle_id, json.dumps({
            "validation_cycle_id": cycle_id,
            "customer_account_id": account,
            "actor_id": RUNNER,
            "report_id": "synthetic-report.xml",
            "state": "pending",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "current_validation_result_id": None,
            "billable_validation_service_delivered": None,
        })),
    )
    db.execute(
        "INSERT INTO cv_requests (account_id, request_key, request_digest, cycle_id) "
        "VALUES (?, ?, ?, ?)",
        (account, request_key, sha256(b"synthetic-report.xml\0<MESSAGE/>").hexdigest(), cycle_id),
    )
    return request_key, cycle_id


@pytest.mark.parametrize(
    "caller",
    ["authorized-runner", "request-key-only", "runner-other-account"],
)
def test_authorize_the_account_and_service_identity_before_lookup(
    tmp_path, monkeypatch, caller,
):
    path = (tmp_path / "it101-r2s1.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.services.account_cycle_validation import CycleStore

    store = CustomerValidationStore()
    assert store.path == path, "SETUP: use only the isolated disposable QA database."
    CycleStore(store).initialize()

    # A high-entropy credential generated only for this test invocation.
    # Never put its plaintext in the grant registry or test output.
    bearer = secrets.token_urlsafe(32)
    token_digest = sha256(bearer.encode("utf-8")).hexdigest()

    with store.connection() as db:
        for account in (ASSIGNED_ACCOUNT, OTHER_ACCOUNT):
            db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                       (account, account, 1))

        own_key, own_cycle = _accepted_record(db, ASSIGNED_ACCOUNT)
        other_key, other_cycle = _accepted_record(db, OTHER_ACCOUNT)
        assert own_key != other_key and own_cycle != other_cycle

        # Proposed persistent service-grant fixture. Explicitly provision
        # this data here, so RED reflects HTTP authorization, not a missing
        # table or a nonexistent grant. No human account is impersonated.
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
            (RUNNER, ASSIGNED_ACCOUNT, "qa", PERMISSION, token_digest),
        )
        assert db.execute("SELECT COUNT(*) FROM qa_service_grants").fetchone()[0] == 1
        assert not db.execute("SELECT 1 FROM entry_users").fetchone()
        assert not db.execute("SELECT 1 FROM entry_memberships").fetchone()

    # Do not mock service authorization. Disable only external browser identity
    # verification, proving that a runner cannot depend on a human session.
    monkeypatch.setattr(entry, "_verified_identity", lambda request: None)

    protected_reads = []
    original_connection = CustomerValidationStore.connection

    def observe(action, table, column, database, trigger):
        if action == sqlite3.SQLITE_READ and table == "cv_requests":
            protected_reads.append((table, column))
        return sqlite3.SQLITE_OK

    @contextmanager
    def observe_request_reads(adapter):
        assert adapter.path == path
        with original_connection(adapter) as db:
            db.set_authorizer(observe)
            try:
                yield db
            finally:
                db.set_authorizer(None)

    monkeypatch.setattr(CustomerValidationStore, "connection", observe_request_reads)

    app = FastAPI()
    app.include_router(entry.router)
    with TestClient(app, raise_server_exceptions=False) as client:
        def lookup(account, key, credential=None):
            headers = {} if credential is None else {"Authorization": "Bearer " + credential}
            return client.get(
                f"/validation-cycles/by-request-key/{key}",
                params={"customer_account_id": account},
                headers=headers,
            )

        if caller == "authorized-runner":
            response = lookup(ASSIGNED_ACCOUNT, own_key, bearer)
            assert response.status_code == 200, (
                "IT-101R2S1: the authenticated QA runner with an active "
                f"account-scoped grant must receive HTTP 200, got {response.status_code}."
            )
            assert protected_reads, "The authorized lookup must consult durable request evidence."
            assert response.json() == {
                "customer_account_id": ASSIGNED_ACCOUNT,
                "request_key": own_key,
                "validation_cycle_id": own_cycle,
            }

            # Even with an authorized account and valid credential, a key
            # belonging to a different account is not an accepted request here.
            response = lookup(ASSIGNED_ACCOUNT, other_key, bearer)
            assert response.status_code == 404
            assert "validation_cycle_id" not in response.json()
        else:
            if caller == "request-key-only":
                response = lookup(ASSIGNED_ACCOUNT, own_key)
            else:
                response = lookup(OTHER_ACCOUNT, other_key, bearer)

            assert response.status_code in (401, 403), (
                "IT-101R2S1: knowing a request key or holding a grant for "
                f"another account must not grant access; got {response.status_code}."
            )
            assert not protected_reads, (
                "Account and service authorization must happen before "
                "reading the protected request-key records."
            )
            assert "validation_cycle_id" not in response.json()
