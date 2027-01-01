"""IT-101R1S3: an absent accepted request is not unavailable evidence.

Exercise the actual HTTP router and disposable SQLite storage. Identity
verification is simulated; authorization remains real. A SQLite authorizer
injects a deterministic read failure for the authoritative request table
without disabling account authorization or contacting any live service.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import sqlite3
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest


ACCOUNT_ID = "it101-r1s3-account"
ACTOR_ID = "it101-r1s3-validator"
IDENTITY_ID = "it101-r1s3-verified-identity"


def _snapshot(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return sha256("\n".join(db.iterdump()).encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    ("condition", "expected_status"),
    [
        ("no-match", 404),
        ("retained-without-cycle", 404),
        ("request-storage-unavailable", 503),
    ],
    ids=["no-match", "retained-without-cycle", "storage-unavailable"],
)
def test_distinguish_absence_from_unavailable_evidence(
    tmp_path, monkeypatch, condition, expected_status,
):
    path = (tmp_path / "it101-r1s3.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.services import account_cycle_validation as cycles
    from app.services import pending_submissions

    store = CustomerValidationStore()
    assert store.path == path, "SETUP: use the disposable test database."
    cycles.CycleStore(store).initialize()
    accepted_key = uuid4().hex
    accepted_cycle_id = str(uuid4())
    package_name = "synthetic.xml"
    content = (
        f'<MESSAGE xmlns="{cycles.NAMESPACE}">'
        '<PROPERTY ValuationUseType="SubjectProperty"><ADDRESS>'
        '<AddressLineText>1 Synthetic Test Way</AddressLineText>'
        '</ADDRESS></PROPERTY></MESSAGE>'
    ).encode("utf-8")
    digest = sha256(package_name.encode("utf-8") + b"\0" + content).hexdigest()

    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (ACTOR_ID, IDENTITY_ID, "Synthetic validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                   (ACCOUNT_ID, "IT-101 isolated evidence account", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (ACCOUNT_ID, ACTOR_ID, "validator", 1))

        # One real-shaped authoritative acceptance record, with a different key
        # from both absent-request examples. This prevents an account-only
        # lookup from returning an unrelated cycle.
        db.execute(
            "INSERT INTO account_validation_cycles "
            "(validation_cycle_id, customer_account_id, state) VALUES (?, ?, ?)",
            (accepted_cycle_id, ACCOUNT_ID, "pending"),
        )
        db.execute(
            "INSERT INTO cv_cycles (cycle_id, document) VALUES (?, ?)",
            (accepted_cycle_id, json.dumps({
                "validation_cycle_id": accepted_cycle_id,
                "customer_account_id": ACCOUNT_ID,
                "actor_id": ACTOR_ID,
                "report_id": package_name,
                "state": "pending",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "current_validation_result_id": None,
                "billable_validation_service_delivered": None,
            })),
        )
        db.execute(
            "INSERT INTO cv_requests (account_id, request_key, request_digest, cycle_id) "
            "VALUES (?, ?, ?, ?)",
            (ACCOUNT_ID, accepted_key, digest, accepted_cycle_id),
        )

    request_key = uuid4().hex
    if condition == "retained-without-cycle":
        # Create a genuine encrypted pending-submission record through the
        # existing retention service. The key is ephemeral test data only.
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            retained = pending_submissions.retain_pending(
                db,
                account_id=ACCOUNT_ID,
                actor_id=ACTOR_ID,
                request_key=request_key,
                digest=digest,
                content=content,
                policy={
                    "enabled": True,
                    "version": "it101-test-retention",
                    "retention_seconds": 600,
                    "max_report_bytes": 4096,
                    "max_account_bytes": 8192,
                },
                key=os.urandom(32),
                now=datetime.now(timezone.utc),
                check_report=lambda data: cycles._subject_hash(data, cycles.ADDRESS_VERSION),
            )
            assert retained is not None, "SETUP: the pending report must exist."
            row = db.execute(
                "SELECT status FROM cv_pending_submissions "
                "WHERE customer_account_id=? AND request_key_hash=?",
                (ACCOUNT_ID, sha256(request_key.encode("utf-8")).hexdigest()),
            ).fetchone()
            assert row is not None and row["status"] == "pending"
            assert db.execute(
                "SELECT 1 FROM cv_requests WHERE account_id=? AND request_key=?",
                (ACCOUNT_ID, request_key),
            ).fetchone() is None

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": IDENTITY_ID})
    app = FastAPI()
    app.include_router(entry.router)
    params = {"customer_account_id": ACCOUNT_ID}

    # Convert an unhandled server error into its actual HTTP 500 response.
    # A missing HTTP 503 translation then fails the behavioral assertion,
    # rather than surfacing as an exception from the test transport.
    with TestClient(app, raise_server_exceptions=False) as client:
        def lookup(key):
            return client.get(f"/validation-cycles/by-request-key/{key}", params=params)

        # Establish that the real router, permission and durable mapping work
        # before exercising the absence or failure case.
        existing = lookup(accepted_key)
        assert existing.status_code == 200, (
            f"SETUP: existing request-key lookup returned HTTP {existing.status_code}."
        )
        assert existing.json() == {
            "customer_account_id": ACCOUNT_ID,
            "request_key": accepted_key,
            "validation_cycle_id": accepted_cycle_id,
        }

        before = _snapshot(path)
        denied_reads = []
        if condition == "request-storage-unavailable":
            # The matching record exists, but SQLite cannot supply it. Do not
            # remove records or alter the database to create the failure.
            request_key = accepted_key
            original_connection = CustomerValidationStore.connection

            def fail_request_reads(action, table, column, database, trigger):
                if action == sqlite3.SQLITE_READ and table == "cv_requests":
                    denied_reads.append((table, column))
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            @contextmanager
            def unavailable_request_store(adapter):
                assert adapter.path == path
                with original_connection(adapter) as db:
                    db.set_authorizer(fail_request_reads)
                    try:
                        yield db
                    finally:
                        db.set_authorizer(None)

            monkeypatch.setattr(CustomerValidationStore, "connection", unavailable_request_store)

            # Confirm that the account remains authorized and the ordinary
            # cycle-ID endpoint still works with the isolated read fault.
            detail = client.get(f"/validation-cycles/{accepted_cycle_id}", params=params)
            assert detail.status_code == 200, "SETUP: the fault must not disable account authorization."
            assert not denied_reads, "SETUP: the fault must target request-key evidence only."

        response = lookup(request_key)
        if condition == "request-storage-unavailable":
            assert denied_reads, "SETUP: SQLite must actually refuse the request-table read."

        assert response.status_code == expected_status, (
            f"IT-101R1S3: {condition} requires HTTP {expected_status}, "
            f"not HTTP {response.status_code}."
        )
        body = response.json()
        # Ordinary error envelope only: never invent a cycle receipt or
        # advertise a structured authorization to resubmit.
        assert set(body) == {"detail"}
        assert isinstance(body["detail"], str) and body["detail"].strip()
        assert _snapshot(path) == before, "Request lookup must not alter the disposable host database."
