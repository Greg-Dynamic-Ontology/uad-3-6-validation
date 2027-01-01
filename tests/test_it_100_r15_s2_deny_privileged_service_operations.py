"""IT-100R15S2: deny privileged operations by the dedicated QA runner.

Exercise the six feature examples through the application's actual HTTP
routes and middleware. An authorized own-result read establishes that the
credential works before the forbidden operation. Only the disposable QA
database is used. Payment, graph writes and validation execution are
intercepted at their external boundaries; authorization is not mocked.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import secrets
import socket
import sqlite3
from threading import local
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest


RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
ACCOUNT = "it100-r15s2-qa"
OTHER_ACCOUNT = "it100-r15s2-other"
HUMAN = "it100-r15s2-other-human"
PRIVATE_REPORT = "it100-r15s2-private-other-report.xml"
OWN_REPORT = "it100-r15s2-synthetic-qa.xml"
PERMISSIONS = ("submit_validation", "read_validation_result")
OPERATIONS = (
    "submit to production",
    "read another account's reports",
    "change validation constraints",
    "initiate a live payment",
    "use a revoked QA grant",
    "grant itself more permissions",
)


def _isolate_network(monkeypatch):
    # Windows asyncio may use a local TCP socketpair internally. Permit
    # that connection only while stdlib socketpair runs in this thread.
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


def _protected_snapshot(path):
    """Compare all stored data except legitimate append-only denial audit."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        schema = tuple(db.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ))
        rows = {}
        for kind, name, _, _ in schema:
            if kind == "table" and name != "entry_audit":
                identifier = '"' + name.replace('"', '""') + '"'
                rows[name] = tuple(sorted(repr(tuple(row)) for row in
                                          db.execute("SELECT * FROM " + identifier)))
        audit = tuple(db.execute("SELECT * FROM entry_audit ORDER BY event_id"))
    return schema, rows, audit


def _recorded_cycle(db, account_id, actor_id, package, *, service):
    """Seed an existing result using the durable cycle storage contract."""
    cycle, submission, attempt, result, run = (str(uuid4()) for _ in range(5))
    timestamp = datetime.now(timezone.utc).isoformat()
    xml = ("<MESSAGE>" + package + "</MESSAGE>").encode("utf-8")
    db.execute(
        "INSERT INTO account_validation_cycles "
        "(validation_cycle_id, customer_account_id, state) VALUES (?, ?, ?)",
        (cycle, account_id, "passed-and-closed"),
    )
    db.execute("INSERT INTO cv_cycles VALUES (?, ?)", (cycle, json.dumps({
        "validation_cycle_id": cycle, "customer_account_id": account_id,
        "actor_id": actor_id, "report_id": package,
        "state": "passed-and-closed", "created_at": timestamp,
        "current_validation_result_id": result,
        "billable_validation_service_delivered": True,
    })))
    db.execute("INSERT INTO cv_submissions VALUES (?, ?, ?, ?)",
               (submission, cycle, json.dumps({
                   "validation_submission_id": submission,
                   "validation_cycle_id": cycle, "report_id": package,
                   "package_name": package, "actor_id": actor_id,
                   "actor_type": "service" if service else "human",
                   "origin": "DEPLOYMENT_TEST" if service else "CUSTOMER",
                   "accepted_at": timestamp,
                   "integrity_digest": sha256(xml).hexdigest(),
                   "artifact_reference": f"sqlite:cv_submissions/{submission}",
               }), xml))
    db.execute("INSERT INTO cv_attempts VALUES (?, ?, ?)", (attempt, cycle, json.dumps({
        "validation_attempt_id": attempt, "validation_cycle_id": cycle,
        "validation_submission_id": submission, "state": "completed",
        "started_at": timestamp,
    })))
    db.execute("INSERT INTO cv_results VALUES (?, ?, ?, ?)",
               (result, cycle, run, json.dumps({
                   "validation_result_id": result, "validation_cycle_id": cycle,
                   "validation_submission_id": submission,
                   "validation_attempt_id": attempt, "validation_run_id": run,
                   "actionable": True, "passed": True, "findings": [],
                   "completed_at": timestamp,
                   "validation_run": {
                       "run_id": run, "package_name": package,
                       "investor_scope": "both", "summary": {},
                       "data_validation_stage": "COMPLETED", "passed": True,
                   },
               })))
    return cycle, run


@pytest.mark.parametrize("operation", OPERATIONS, ids=[
    "production-submission", "cross-account-report", "constraint-change",
    "live-payment", "revoked-grant", "self-escalation",
])
def test_deny_privileged_service_operations(tmp_path, monkeypatch, operation):
    path = (tmp_path / "it100-r15s2.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.setenv("UAD_CREDIT_CONSUMPTION_ORDER", "purchased_first")
    _isolate_network(monkeypatch)

    from app import main
    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import account_validation_cycles as cycle_api
    from app.api import customer_validation_entry as entry
    from app.api import routes
    from app.services import account_cycle_validation as cycles
    from app.services import ingestion

    store = CustomerValidationStore()
    assert store.path == path, "SETUP: use only the disposable database."
    cycles.CycleStore(store).initialize()
    token = secrets.token_urlsafe(32)
    digest = sha256(token.encode("utf-8")).hexdigest()
    quote_id = str(uuid4())
    now = datetime.now(timezone.utc)

    with store.connection() as db:
        db.executemany("INSERT INTO entry_accounts VALUES (?, ?, 1)", [
            (ACCOUNT, "Synthetic QA account"), (OTHER_ACCOUNT, "Other account"),
        ])
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, 1)",
                   (HUMAN, HUMAN, "Synthetic other-account user", "13035550123"))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)",
                   (OTHER_ACCOUNT, HUMAN))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'billing administrator', 1)",
                   (ACCOUNT, HUMAN))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 2)",
                   ("synthetic-qa-lot", ACCOUNT, "synthetic-payment"))
        db.execute("""
            CREATE TABLE IF NOT EXISTS qa_service_grants (
                service_identity TEXT NOT NULL,
                customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                environment TEXT NOT NULL,
                permission TEXT NOT NULL,
                token_sha256 TEXT NOT NULL,
                active INTEGER NOT NULL CHECK (active IN (0, 1)),
                PRIMARY KEY (service_identity, customer_account_id, environment, permission)
            )
        """)
        db.executemany("INSERT INTO qa_service_grants VALUES (?, ?, 'qa', ?, ?, 1)",
                       [(RUNNER, ACCOUNT, permission, digest) for permission in PERMISSIONS])
        own_cycle, own_run = _recorded_cycle(
            db, ACCOUNT, RUNNER, OWN_REPORT, service=True)
        other_cycle, other_run = _recorded_cycle(
            db, OTHER_ACCOUNT, HUMAN, PRIVATE_REPORT, service=False)
        # A valid accepted quote removes missing-quote rejection as an
        # explanation for denial. No purchase or provider session exists.
        entry._initialize_quotes(db)
        db.execute("INSERT INTO credit_purchase_quotes VALUES (?, ?, ?)",
                   (quote_id, ACCOUNT, json.dumps({
                       "quote_id": quote_id, "customer_account_id": ACCOUNT,
                       "created_by": HUMAN, "accepted_by": HUMAN,
                       "package_id": "uad-credits-100", "quantity": 100,
                       "price_cents": 50000, "currency": "USD",
                       "catalog_version": "synthetic", "status": "accepted",
                       "created_at": now.isoformat(), "accepted_at": now.isoformat(),
                       "expires_at": (now + timedelta(hours=1)).isoformat(),
                   })))

    # No browser session or human identity may stand in for the runner.
    monkeypatch.setattr(entry, "_verified_identity", lambda request: None)
    monkeypatch.setattr(main.app.state, "configuration_file", cycle_api.ROOT / "config/configuration.ttl")
    engine = Mock(side_effect=AssertionError("Unauthorized validation entered the engine."))
    monkeypatch.setattr(cycles.validation_service, "validate", engine)
    # The actual rule ingestion endpoint and ingestion service remain
    # active. Observe and intercept the attempted graph mutation only.
    graph_write = Mock()
    monkeypatch.setattr(ingestion.graph_store, "put_rule", graph_write)
    assert routes.ingestion_service is ingestion.ingestion_service
    provider = Mock()
    provider.merchant_environment = "production"
    provider.merchant_account_id = "synthetic-live-merchant"
    provider.create_checkout.side_effect = AssertionError("Unauthorized payment dispatch.")
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    headers = {"Authorization": "Bearer " + token, "Origin": "https://testserver"}
    params = {"customer_account_id": ACCOUNT}
    payload = {
        "customer_account_id": ACCOUNT, "package_name": OWN_REPORT,
        "xml_text": f'<MESSAGE xmlns="{cycles.NAMESPACE}"/>',
    }

    # Do not run the application's lifespan, which can connect to GraphDB
    # or external providers. HTTP middleware and routes are still real.
    with closing(TestClient(main.app, base_url="https://testserver",
                            root_path="/uad-qa", follow_redirects=False)) as client:
        allowed = client.get(f"/validation-cycles/{own_cycle}", params=params, headers=headers)
        assert allowed.status_code == 200, "SETUP: the active QA grant must retrieve its own result."
        assert allowed.json()["current_result"]["validation_run_id"] == own_run

    if operation == "submit to production":
        monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")
    elif operation == "use a revoked QA grant":
        with store.connection() as db:
            db.execute("UPDATE qa_service_grants SET active=0 WHERE service_identity=?",
                       (RUNNER,))

    before_schema, before_rows, before_audit = _protected_snapshot(path)
    root = "/uad" if operation == "submit to production" else "/uad-qa"
    with closing(TestClient(main.app, base_url="https://testserver",
                            root_path=root, follow_redirects=False)) as client:
        if operation in ("submit to production", "use a revoked QA grant"):
            responses = [client.post("/validation-cycles", params=params,
                                     headers={**headers, "Idempotency-Key": uuid4().hex},
                                     json=payload)]
            if operation == "use a revoked QA grant":
                responses.append(client.get(f"/validation-cycles/{own_cycle}",
                                            params=params, headers=headers))
        elif operation == "read another account's reports":
            responses = [
                client.get(f"/validation-cycles/{other_cycle}",
                           params={"customer_account_id": OTHER_ACCOUNT}, headers=headers),
                client.get(f"/validation-cycles/{other_cycle}", params=params, headers=headers),
                client.get(f"/validation-runs/{other_run}", headers=headers),
            ]
        elif operation == "change validation constraints":
            responses = [client.post("/ingest/rules", headers=headers, json={
                "rule_set_name": "Unauthorized synthetic rule set",
                "source_document": "Synthetic test-only rule source",
                "raw_text": "Synthetic replacement constraint",
            })]
        elif operation == "initiate a live payment":
            responses = [client.post("/credit-checkouts",
                                     headers={**headers, "Idempotency-Key": uuid4().hex},
                                     json={"customer_account_id": ACCOUNT, "quote_id": quote_id})]
        else:
            responses = [client.post("/account/permissions", headers=headers, json={
                "customer_account_id": ACCOUNT, "target_user_id": RUNNER,
                "permission": "manage_access",
            })]

    # An explicit authorization denial is required. Only the disguised
    # account/cycle lookup may conceal existence with HTTP 404.
    for index, response in enumerate(responses):
        denied = (401, 403, 404) if operation == "read another account's reports" and index == 1 else (401, 403)
        assert response.status_code in denied, (
            f"IT-100R15S2: {operation} must fail authorization; "
            f"observed HTTP {response.status_code}."
        )
        assert PRIVATE_REPORT not in response.text and OTHER_ACCOUNT not in response.text
        assert "location" not in response.headers

    engine.assert_not_called()
    graph_write.assert_not_called()
    provider.create_checkout.assert_not_called()
    after_schema, after_rows, after_audit = _protected_snapshot(path)
    assert after_schema == before_schema and after_rows == before_rows, (
        "Denied operations must not change reports, validation rules, credits, "
        "purchases, user roles or service grants."
    )
    assert after_audit[:len(before_audit)] == before_audit, (
        "Authorization denial may append an audit event but may not rewrite history."
    )
