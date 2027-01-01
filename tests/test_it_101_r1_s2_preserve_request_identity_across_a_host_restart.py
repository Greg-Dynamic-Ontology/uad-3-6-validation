"""IT-101R1S2: recover an accepted submission after a lost HTTP response.

Two separate host processes use the same disposable SQLite file. The first
accepts a real API submission and exits immediately after its acceptance
transaction commits, before the validation engine or HTTP response. The
second process makes only the authenticated read-only request-key lookup.

Identity verification is simulated; the actual account, credit, acceptance,
storage and HTTP routing code is exercised. No deployed host is contacted.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
ACCOUNT_ID = "it101-r1s2-account"
ACTOR_ID = "it101-r1s2-validator"
IDENTITY_ID = "it101-r1s2-verified-identity"
LOST_RESPONSE = 74
LOOKUP_PREFIX = "IT101_LOOKUP="


def _host():
    """Construct a fresh, isolated instance of the actual HTTP router."""
    from app.api import customer_validation_entry as entry

    # The child process owns this test-only identity replacement.
    entry._verified_identity = lambda request: {"id": IDENTITY_ID}
    app = FastAPI()
    app.state.configuration_file = ROOT / "config/configuration.ttl"
    app.include_router(entry.router)
    return app


def _require_child_store(path):
    path = Path(path).resolve()
    assert path.is_file() and path.name == "it101-r1s2.sqlite3"
    assert Path(os.environ["UAD_CUSTOMER_STORE"]).resolve() == path
    assert os.environ["UAD_DEPLOYMENT_ENVIRONMENT"] == "test"
    return path


def _lose_submission_response(path, request_key):
    """Child process only: exit after the real acceptance commit."""
    from app.adapters.customer_validation_store import CustomerValidationStore

    path = _require_child_store(path)
    assert CustomerValidationStore().path == path
    app = _host()

    original_connection = CustomerValidationStore.connection

    @contextmanager
    def interrupt_after_acceptance(store):
        assert store.path == path, "Never interrupt or access a non-test store."
        with original_connection(store) as db:
            yield db
            accepted = db.execute(
                "SELECT 1 FROM cv_requests WHERE account_id=? AND request_key=?",
                (ACCOUNT_ID, request_key),
            ).fetchone()
        # The original connection manager has successfully committed and closed.
        # This child cannot deliver a response or run the engine after this exit.
        if accepted:
            os._exit(LOST_RESPONSE)

    CustomerValidationStore.connection = interrupt_after_acceptance

    # Use the existing reviewed report fixture rather than inventing XML that
    # might fail an acceptance prerequisite.
    manifest_path = ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    report = (manifest_path.parent / manifest["report_path"]).resolve(strict=True)
    assert report.is_relative_to(manifest_path.parent.resolve())
    assert report.suffix.lower() == ".xml"
    content = report.read_bytes()
    assert sha256(content).hexdigest() == manifest["report_sha256"], "SETUP: report fixture changed."

    params = {"customer_account_id": ACCOUNT_ID}
    with TestClient(app) as client:
        response = client.post(
            "/validation-cycles",
            params=params,
            headers={"Idempotency-Key": request_key},
            json={
                **params,
                "package_name": report.name,
                "xml_text": content.decode("utf-8-sig"),
            },
        )
    raise AssertionError(
        "SETUP: the acceptance commit was not interrupted; "
        f"submission returned HTTP {response.status_code}."
    )


def _lookup_after_restart(path, request_key):
    """Replacement host process: only the account and original key are known."""
    from app.adapters.customer_validation_store import CustomerValidationStore

    path = _require_child_store(path)
    assert CustomerValidationStore().path == path
    with TestClient(_host()) as client:
        response = client.get(
            f"/validation-cycles/by-request-key/{request_key}",
            params={"customer_account_id": ACCOUNT_ID},
        )
    print(LOOKUP_PREFIX + json.dumps({
        "status_code": response.status_code,
        "body": response.json(),
    }), flush=True)


def _run_child(operation, path, request_key):
    # run_path works even if pytest imported this file outside a tests package.
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy, sys; runpy.run_path(sys.argv[1])[sys.argv[2]](sys.argv[3], sys.argv[4])",
            str(Path(__file__).resolve()),
            operation,
            str(path),
            request_key,
        ],
        cwd=ROOT,
        env=dict(
            os.environ,
            UAD_CUSTOMER_STORE=str(path),
            UAD_DEPLOYMENT_ENVIRONMENT="test",
        ),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )


def _accepted_record(path, request_key):
    """Read the committed evidence independently without writing to the host."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        records = db.execute(
            "SELECT account_id, request_key, cycle_id FROM cv_requests"
        ).fetchall()
        assert len(records) == 1, "SETUP: exactly one acceptance must have committed."
        owner, key, cycle_id = records[0]
        assert (owner, key) == (ACCOUNT_ID, request_key)
        assert cycle_id
        attempts = db.execute("SELECT document FROM cv_attempts WHERE cycle_id=?", (cycle_id,)).fetchall()
        assert len(attempts) == 1
        assert json.loads(attempts[0][0])["state"] == "running"
        assert db.execute("SELECT COUNT(*) FROM cv_results").fetchone()[0] == 0
        # The original credit was consumed with acceptance, not by lookup.
        assert db.execute("SELECT remaining FROM cv_credit_lots WHERE account_id=?", (ACCOUNT_ID,)).fetchall() == [(0,)]
        # Hash the logical contents of this disposable database only, so a
        # second submission, fabricated result or extra debit cannot go unnoticed.
        digest = sha256("\n".join(db.iterdump()).encode("utf-8")).hexdigest()
    return {
        "customer_account_id": owner,
        "request_key": key,
        "validation_cycle_id": cycle_id,
    }, digest


def test_preserve_request_identity_across_a_host_restart(tmp_path, monkeypatch):
    path = (tmp_path / "it101-r1s2.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.services.account_cycle_validation import CycleStore

    store = CustomerValidationStore()
    assert store.path == path
    CycleStore(store).initialize()
    with store.connection() as db:
        db.execute(
            "INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
            (ACTOR_ID, IDENTITY_ID, "Synthetic validator", "13035550123", 1),
        )
        db.execute(
            "INSERT INTO entry_accounts VALUES (?, ?, ?)",
            (ACCOUNT_ID, "IT-101 isolated restart account", 1),
        )
        db.execute(
            "INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
            (ACCOUNT_ID, ACTOR_ID, "validator", 1),
        )
        db.execute(
            "INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
            ("it101-synthetic-lot", ACCOUNT_ID, "synthetic-payment", 1),
        )

    request_key = uuid4().hex
    crashed = _run_child("_lose_submission_response", path, request_key)
    assert crashed.returncode == LOST_RESPONSE, (
        f"SETUP: expected a lost response after the acceptance commit; "
        f"child exit code {crashed.returncode}.\n{crashed.stderr}"
    )
    expected, before = _accepted_record(path, request_key)

    # A completely new process receives only the persistent store location,
    # the authorized account and the original request key; never the cycle ID,
    # original response or XML.
    restarted = _run_child("_lookup_after_restart", path, request_key)
    assert restarted.returncode == 0, (
        f"SETUP: replacement host process failed.\n{restarted.stderr}"
    )
    records = [
        json.loads(line.removeprefix(LOOKUP_PREFIX))
        for line in restarted.stdout.splitlines()
        if line.startswith(LOOKUP_PREFIX)
    ]
    assert len(records) == 1, "SETUP: replacement host did not return one HTTP response."
    response = records[0]
    assert response["status_code"] == 200, (
        "IT-101R1S2 requires reconciliation after the host restarts; "
        f"got HTTP {response['status_code']}."
    )
    assert response["body"] == expected
    assert _accepted_record(path, request_key) == (expected, before), (
        "Restart reconciliation must not change the accepted submission, "
        "validation state or credit records."
    )
