"""IT-100R14S2: caller-supplied test labels never exempt a customer from billing.

Exercise the normal in-process submission endpoint, actual account permission
checks, durable submission attribution and credit ledger. The server is
configured as production solely within this disposable test. Only external
identity verification and the appraisal validator/coverage are simulated.
No live service, payment, credentials, real customer, or GraphDB is used.
"""
from contextlib import closing
from hashlib import sha256
import json
import socket
import sqlite3
from threading import local
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest


ACCOUNT = "it100-r14s2-customer"
ACTOR = "it100-r14s2-validator"
IDENTITY = "it100-r14s2-verified-identity"
LOT = "it100-r14s2-synthetic-credit"
LABEL = "DEPLOYMENT_TEST"


def _isolate_network(monkeypatch):
    """Block connections except stdlib socketpair's internal loopback.

    On Windows, asyncio's in-process event loop may create a socketpair
    with a short-lived local TCP listener. That is not a request to any
    application or external service. Permit only the internal connection
    during the original socketpair call, in that same thread.
    """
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
            raise AssertionError("SETUP: this test must not use a live network.")

        return connect

    monkeypatch.setattr(socket, "socketpair", internal_pair)
    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex))


@pytest.mark.parametrize("label_location", ["header", "xml", "json"])
def test_prevent_a_billing_bypass(tmp_path, monkeypatch, label_location):
    path = (tmp_path / "it100-r14s2.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")
    monkeypatch.setenv("UAD_CREDIT_CONSUMPTION_ORDER", "purchased_first")
    _isolate_network(monkeypatch)

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.models.validation import ValidationRun
    from app.services import account_cycle_validation as cycles

    store = CustomerValidationStore()
    assert store.path == path, "SETUP: use only the disposable customer store."
    ledger = cycles.CycleStore(store)
    ledger.initialize()

    # Ordinary synthetic customer membership, no QA service grant or test
    # privilege. Only one available credit, so a bypass can be detected.
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)",
                   (ACCOUNT, "Synthetic production customer"))
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, 1)",
                   (ACTOR, IDENTITY, "Synthetic validator", "13035550123"))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)",
                   (ACCOUNT, ACTOR))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 1)",
                   (LOT, ACCOUNT, "synthetic-payment"))
    assert ledger.available_credits(ACCOUNT) == 1

    # Supply the verified identity only. Resolve its real account context
    # and validation membership through the existing server authorization.
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": IDENTITY})

    headers = {}
    extra = {}
    xml_label = ""
    if label_location == "header":
        headers = {"X-Submission-Origin": LABEL, "X-UAD-Submission-Origin": LABEL}
    elif label_location == "xml":
        xml_label = f"<SubmissionOrigin>{LABEL}</SubmissionOrigin>"
    else:
        # Even explicit caller-provided principal/origin metadata must not
        # replace server-authenticated facts, nor exempt normal billing.
        extra = {
            "origin": LABEL,
            "actor_type": "service",
            "actor_id": "UAD_DEPLOYMENT_TEST_RUNNER",
            "service_identity": "UAD_DEPLOYMENT_TEST_RUNNER",
            "environment": "qa",
        }

    package = "synthetic-labeled.xml"
    xml = (
        f'<MESSAGE xmlns="{cycles.NAMESPACE}">{xml_label}'
        '<PROPERTY ValuationUseType="SubjectProperty"><ADDRESS>'
        '<AddressLineText>1 Synthetic Way</AddressLineText>'
        '</ADDRESS></PROPERTY></MESSAGE>'
    )
    payload = {"customer_account_id": ACCOUNT, "package_name": package,
               "xml_text": xml, **extra}
    schema_digest = sha256(b"synthetic-schema").hexdigest()
    rules_digest = sha256(b"synthetic-constraints").hexdigest()
    rule = "synthetic-rule"
    selected = {
        "schema": {"sha256": schema_digest, "version": "synthetic"},
        "constraint_sets": [{"source_sha256": rules_digest,
                             "evaluated_rule_ids": [rule]}],
        "evaluation_scope": {},
    }
    monkeypatch.setattr(cycles, "current_coverage", lambda: selected)
    calls = []

    def validate(request):
        calls.append(request.package_name)
        assert request.package_name == package and request.xml_text == xml
        return ValidationRun(
            run_id=str(uuid4()), package_name=package,
            source_sha256=sha256(xml.encode("utf-8")).hexdigest(),
            investor_scope="both", summary={}, processing_status="completed",
            data_validation_stage="COMPLETED", passed=True,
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
    app = FastAPI()
    app.state.configuration_file = cycles.ROOT / "config/configuration.ttl"
    app.include_router(entry.router)

    def snapshot():
        # Read committed evidence from another connection, not from a
        # response or mocked billing function.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            records = db.execute(
                "SELECT cycle_id, document, content FROM cv_submissions"
            ).fetchall()
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT document FROM cv_credit_history ORDER BY event_id"
            )]
            grants = db.execute(
                "SELECT account_id, initial_cycle_id, credit_lot_id FROM cv_validation_entitlements"
            ).fetchall()
            balance = db.execute(
                "SELECT remaining FROM cv_credit_lots WHERE lot_id=? AND account_id=?",
                (LOT, ACCOUNT),
            ).fetchone()[0]
            return records, events, grants, balance, tuple(db.iterdump())

    key = uuid4().hex
    with TestClient(app) as client:
        def submit(request_key):
            return client.post(
                "/validation-cycles",
                params={"customer_account_id": ACCOUNT},
                headers={**headers, "Idempotency-Key": request_key},
                json=payload,
            )

        accepted = submit(key)
        assert accepted.status_code == 201, (
            "The funded, authorized customer submission must follow the "
            f"ordinary acceptance path; got HTTP {accepted.status_code}."
        )
        assert accepted.json()["customer_account_id"] == ACCOUNT
        cycle_id = accepted.json()["validation_cycle_id"]
        records, events, grants, balance, durable_state = snapshot()
        assert len(records) == 1
        stored_cycle, document, content = records[0]
        assert stored_cycle == cycle_id and content == xml.encode("utf-8")
        record = json.loads(document)
        assert record.get("origin") == "CUSTOMER", (
            "IT-100R14S2: supplied DEPLOYMENT_TEST labeling must not change "
            f"the server-derived origin; found {record.get('origin')!r}."
        )
        assert record.get("actor_id") == ACTOR
        assert record.get("actor_type") == "human"

        debits = [event for event in events
                  if event["event_type"] == "validation_credit_consumed"]
        assert len(debits) == 1 and balance == 0, (
            "IT-100R14S2: the supplied label must not exempt the submission "
            "from the ordinary one-credit debit."
        )
        debit = debits[0]
        assert (debit["customer_account_id"], debit["actor_id"],
                debit["validation_credit_lot_id"], debit["validation_cycle_id"],
                debit["quantity"]) == (ACCOUNT, ACTOR, LOT, cycle_id, 1)
        assert grants == [(ACCOUNT, cycle_id, LOT)]
        assert calls == [package]

        # A legitimate replay remains free of a second debit, for the
        # normal idempotency reason rather than the untrusted test label.
        replay = submit(key)
        assert replay.status_code == 201
        assert replay.json()["validation_cycle_id"] == cycle_id
        assert snapshot()[-1] == durable_state and calls == [package]

        # Same customer and same forged label, but no remaining credit
        # and a distinct request key. It must not become a free validation.
        blocked = submit(uuid4().hex)
        assert blocked.status_code == 402, (
            "IT-100R14S2: an unfunded customer must not obtain a billable "
            f"validation by claiming DEPLOYMENT_TEST; got HTTP {blocked.status_code}."
        )
        assert "validation_cycle_id" not in blocked.json()
        assert calls == [package], "A refused submission must not run validation."
        assert snapshot()[-1] == durable_state, (
            "The refusal must not add a submission, cycle, debit or entitlement, "
            "or alter the existing accepted evidence."
        )
