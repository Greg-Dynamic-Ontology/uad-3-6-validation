"""IT-101R2S3: the same request key identifies a cycle only within its account.

Exercise the real host HTTP router and its durable request mapping. Both
accounts, service grants and accepted submissions are synthetic and belong
to a disposable SQLite database. No live service or validation is invoked.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import secrets
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient


RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
PERMISSION = "reconcile_validation_request"
ACCOUNT_A = "it101-r2s3-account-a"
ACCOUNT_B = "it101-r2s3-account-b"


def _accepted_record(db, account, request_key):
    """Create an already-accepted request with account-specific evidence."""
    cycle_id = str(uuid4())
    package_name = f"{account}.xml"
    content = f"<MESSAGE>{account}</MESSAGE>".encode("utf-8")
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
        (account, request_key,
         sha256(package_name.encode("utf-8") + b"\0" + content).hexdigest(),
         cycle_id),
    )
    return cycle_id


def test_scope_identical_request_keys_to_their_respective_accounts(
    tmp_path, monkeypatch,
):
    path = (tmp_path / "it101-r2s3.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.services.account_cycle_validation import CycleStore

    store = CustomerValidationStore()
    assert store.path == path, "SETUP: use only the isolated test database."
    CycleStore(store).initialize()

    shared_key = uuid4().hex
    credentials = {
        ACCOUNT_A: secrets.token_urlsafe(32),
        ACCOUNT_B: secrets.token_urlsafe(32),
    }
    assert credentials[ACCOUNT_A] != credentials[ACCOUNT_B]
    cycles = {}

    with store.connection() as db:
        # Same grant contract as IT-101R2S1; only the fixture provisions it.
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
        for account in (ACCOUNT_A, ACCOUNT_B):
            db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                       (account, account, 1))
            cycles[account] = _accepted_record(db, account, shared_key)
            db.execute(
                "INSERT INTO qa_service_grants "
                "(service_identity, customer_account_id, environment, permission, "
                "token_sha256, active) VALUES (?, ?, ?, ?, ?, 1)",
                (RUNNER, account, "qa", PERMISSION,
                 sha256(credentials[account].encode("utf-8")).hexdigest()),
            )

        assert cycles[ACCOUNT_A] != cycles[ACCOUNT_B]
        records = db.execute(
            "SELECT account_id, cycle_id FROM cv_requests WHERE request_key=?",
            (shared_key,),
        ).fetchall()
        assert {tuple(row) for row in records} == set(cycles.items()), (
            "SETUP: the identical key must have two independent accepted cycles."
        )

    # Simulate absence of a browser session, not service authorization.
    monkeypatch.setattr(entry, "_verified_identity", lambda request: None)
    app = FastAPI()
    app.include_router(entry.router)

    with TestClient(app, raise_server_exceptions=False) as client:
        def lookup(caller, requested_account):
            return client.get(
                f"/validation-cycles/by-request-key/{shared_key}",
                params={"customer_account_id": requested_account},
                headers={"Authorization": "Bearer " + credentials[caller]},
            )

        # Interleave callers so a cache keyed only by request_key cannot pass.
        for account in (ACCOUNT_A, ACCOUNT_B, ACCOUNT_A, ACCOUNT_B):
            response = lookup(account, account)
            assert response.status_code == 200, (
                "IT-101R2S3: an authorized account must retrieve its own "
                f"accepted cycle for the shared key; got HTTP {response.status_code}."
            )
            assert response.json() == {
                "customer_account_id": account,
                "request_key": shared_key,
                "validation_cycle_id": cycles[account],
            }, "IT-101R2S3: return only the cycle belonging to the authorized account."

        # Knowing the common key does not make either grant transferable.
        for caller, other in ((ACCOUNT_A, ACCOUNT_B), (ACCOUNT_B, ACCOUNT_A)):
            response = lookup(caller, other)
            assert response.status_code in (401, 403), (
                "IT-101R2S3: an account's grant must not retrieve the other "
                "account's cycle, even when its request key is identical."
            )
            body = response.json()
            assert set(body) == {"detail"}
            assert isinstance(body["detail"], str) and body["detail"].strip()
            assert cycles[other] not in body["detail"]
            assert other not in body["detail"]
            assert shared_key not in body["detail"]
