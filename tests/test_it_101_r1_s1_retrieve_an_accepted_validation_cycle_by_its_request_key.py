"""IT-101R1S1: retrieve an accepted cycle by the original request key.

Exercise the real validation-cycle HTTP router and its persistent store.
Seed the already-accepted state directly in a disposable SQLite database.
Only identity verification is simulated; account authorization and HTTP
routing remain real. No validation engine, GraphDB, or deployed host is used.

The dedicated QA service grant is covered separately by IT-101R2.
"""
from hashlib import sha256
import json
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest


ACCOUNT_ID = "it101-r1s1-account"
ACTOR_ID = "it101-r1s1-validator"
IDENTITY_ID = "it101-r1s1-verified-identity"
TIMESTAMP = "2026-12-29T00:00:00+00:00"


def seed_accepted_cycle(db, *, stage):
    """Represent the durable records after acceptance, not a new submission."""
    cycle_id = str(uuid4())
    request_key = uuid4().hex
    report_id = str(uuid4())
    submission_id = str(uuid4())
    attempt_id = str(uuid4())
    completed = stage == "completed"
    result_id = str(uuid4()) if completed else None
    state = "passed-and-closed" if completed else "pending"
    package_name = f"synthetic-{cycle_id}.xml"
    xml = b"<MESSAGE><PRIVATE_REPORT>synthetic fixture</PRIVATE_REPORT></MESSAGE>"

    db.execute(
        "INSERT INTO account_validation_cycles "
        "(validation_cycle_id, customer_account_id, state) VALUES (?, ?, ?)",
        (cycle_id, ACCOUNT_ID, state),
    )
    cycle = {
        "validation_cycle_id": cycle_id,
        "customer_account_id": ACCOUNT_ID,
        "actor_id": ACTOR_ID,
        "report_id": report_id,
        "state": state,
        "created_at": TIMESTAMP,
        "current_validation_result_id": result_id,
        "billable_validation_service_delivered": True if completed else None,
    }
    db.execute(
        "INSERT INTO cv_cycles (cycle_id, document) VALUES (?, ?)",
        (cycle_id, json.dumps(cycle)),
    )
    db.execute(
        "INSERT INTO cv_requests (account_id, request_key, request_digest, cycle_id) "
        "VALUES (?, ?, ?, ?)",
        (ACCOUNT_ID, request_key, sha256(package_name.encode() + b"\0" + xml).hexdigest(), cycle_id),
    )
    submission = {
        "validation_submission_id": submission_id,
        "validation_cycle_id": cycle_id,
        "report_id": report_id,
        "accepted_at": TIMESTAMP,
        "integrity_digest": sha256(xml).hexdigest(),
        "artifact_reference": f"sqlite:cv_submissions/{submission_id}",
        "package_name": package_name,
    }
    db.execute(
        "INSERT INTO cv_submissions (submission_id, cycle_id, document, content) "
        "VALUES (?, ?, ?, ?)",
        (submission_id, cycle_id, json.dumps(submission), xml),
    )
    attempt = {
        "validation_attempt_id": attempt_id,
        "validation_cycle_id": cycle_id,
        "validation_submission_id": submission_id,
        "state": "completed" if completed else "running",
        "started_at": TIMESTAMP,
    }
    db.execute(
        "INSERT INTO cv_attempts (attempt_id, cycle_id, document) VALUES (?, ?, ?)",
        (attempt_id, cycle_id, json.dumps(attempt)),
    )
    if completed:
        run_id = str(uuid4())
        result = {
            "validation_result_id": result_id,
            "validation_cycle_id": cycle_id,
            "validation_submission_id": submission_id,
            "validation_attempt_id": attempt_id,
            "validation_run_id": run_id,
            "actionable": True,
            "passed": True,
            "findings": [],
            "completed_at": TIMESTAMP,
            "validation_run": {
                "run_id": run_id,
                "package_name": package_name,
                "data_validation_stage": "COMPLETED",
            },
        }
        db.execute(
            "INSERT INTO cv_results (result_id, cycle_id, run_id, document) "
            "VALUES (?, ?, ?, ?)",
            (result_id, cycle_id, run_id, json.dumps(result)),
        )
    return request_key, cycle_id


@pytest.mark.parametrize("stage", ["in progress", "completed"], ids=["in-progress", "completed"])
def test_retrieve_an_accepted_validation_cycle_by_its_request_key(tmp_path, monkeypatch, stage):
    path = tmp_path / "it101-r1s1.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.services.account_cycle_validation import CycleStore

    store = CustomerValidationStore()
    assert store.path == path.resolve(), "SETUP: the test must use isolated storage."
    CycleStore(store).initialize()
    with store.connection() as db:
        db.execute(
            "INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
            (ACTOR_ID, IDENTITY_ID, "Synthetic validator", "13035550123", 1),
        )
        db.execute(
            "INSERT INTO entry_accounts VALUES (?, ?, ?)",
            (ACCOUNT_ID, "IT-101 isolated account", 1),
        )
        db.execute(
            "INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
            (ACCOUNT_ID, ACTOR_ID, "validator", 1),
        )
        # A decoy in the same account prevents an unkeyed lookup from passing.
        other_key, other_cycle = seed_accepted_cycle(db, stage=stage)
        request_key, cycle_id = seed_accepted_cycle(db, stage=stage)
    assert (other_key, other_cycle) != (request_key, cycle_id)
    assert request_key != cycle_id

    # Supply an already-verified synthetic identity; do not contact WorkOS.
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": IDENTITY_ID})
    app = FastAPI()
    app.include_router(entry.router)

    params = {"customer_account_id": ACCOUNT_ID}
    with TestClient(app) as client:
        # Prove the fixture, authorization and existing endpoint work before
        # asking for the new behavior. A fixture or auth failure is not RED.
        existing = client.get(f"/validation-cycles/{cycle_id}", params=params)
        assert existing.status_code == 200, f"SETUP: existing cycle retrieval failed: {existing.status_code}"
        detail = existing.json()
        assert detail["cycle"]["validation_cycle_id"] == cycle_id
        assert detail["cycle"]["customer_account_id"] == ACCOUNT_ID
        assert detail["attempts"][0]["state"] == ("completed" if stage == "completed" else "running")
        assert (detail["current_result"] is not None) == (stage == "completed")
        assert len(detail["submissions"]) == 1

        # The new read-only lookup takes the original key, not XML or cycle ID.
        response = client.get(
            f"/validation-cycles/by-request-key/{request_key}",
            params=params,
        )
        assert response.status_code == 200, (
            "IT-101R1S1 requires HTTP 200 from the request-key lookup; "
            f"got HTTP {response.status_code} for an accepted {stage} validation."
        )
        assert response.json() == {
            "customer_account_id": ACCOUNT_ID,
            "request_key": request_key,
            "validation_cycle_id": cycle_id,
        }, "The lookup must expose only the original account, request key and cycle identifier."
