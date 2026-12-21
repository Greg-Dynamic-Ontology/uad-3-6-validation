"""IT-92R1S1. Real service transactions, independent SQLite readers, no live payments."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from rdflib import Graph

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore as Store
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles, customer_invitations as invites
from app.services import merchant_payouts as payouts, validation_credits as credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_79_r3_s2_recover_interrupted_onboarding import customer, DETAILS, EMAIL, ORIGIN


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def snapshot(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        return {name: rows for name, in tables
                if (rows := db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall())}


class Interrupted(sqlite3.OperationalError):
    pass


class Probe:
    def __init__(self, db, fault):
        self.db = db
        self.fault = fault
        self.writes = []

    def __getattr__(self, key):
        return getattr(self.db, key)

    def execute(self, sql, *args, **kwargs):
        cursor = self.db.execute(sql, *args, **kwargs)
        statement = " ".join(sql.lower().split())
        if statement.startswith(("insert ", "update ", "delete ", "replace ")):
            self.writes.append(statement)
            if self.fault == len(self.writes):
                raise Interrupted(statement)
        return cursor


def exercise(store, patch, operation, marker, check, dispatch=None, accepted=(200, 201, 202), terminal=False):
    """Discover the target transaction at precommit, then fail each DML in turn."""
    original = Store.connection
    path = store.path
    baseline = snapshot(path)
    target = None
    writes = []
    graph_writes = Mock()
    synchronize = credits.sync_credit_provenance
    sent = dispatch.call_count if dispatch else 0

    def interrupt(at):
        nonlocal target, writes
        seen = []
        hit = []

        @contextmanager
        def connection(current):
            nonlocal target, writes
            assert current.path == path
            position = len(seen)
            seen.append(position)
            before = snapshot(path)
            try:
                with original(current) as db:
                    probe = Probe(db, at if position == target else None)
                    yield probe
                    if at is None and any(marker in sql for sql in probe.writes):
                        target, writes = position, probe.writes
                        raise Interrupted("before commit")
            except Interrupted:
                hit.append(position)
                assert snapshot(path) == before, (marker, at, "partial commit")
                raise

        with patch.context() as scoped:
            scoped.setattr(credits, "sync_credit_provenance", graph_writes)
            scoped.setattr(payouts, "project_reconciled_payout", graph_writes)
            scoped.setattr(Store, "connection", connection)
            try:
                operation()
            except Interrupted:
                pass
        assert hit == [target], (marker, at, hit)
        graph_writes.assert_not_called()
        if dispatch:
            assert dispatch.call_count == sent
        if terminal:
            # The preceding acceptance is already durable. Test the target rollback
            # above before the exception handler can start a separate compensation.
            return
        assert snapshot(path) == baseline, (marker, at, "unexpected durable changes")

    with closing(sqlite3.connect(":memory:")) as backup:
        if terminal:
            with closing(sqlite3.connect(path)) as source:
                source.backup(backup)
        interrupt(None)
        for index in range(1, len(writes) + 1):
            if terminal:
                with closing(sqlite3.connect(path)) as dst:
                    backup.backup(dst)
            interrupt(index)

    # Keep the last interrupted database intact. Replaying the original request
    # must resolve the durable attempt without a second charge.
    for attempt in range(2):
        response = operation()
        if hasattr(response, "status_code"):
            assert response.status_code in accepted, response.text[:300]
        current = snapshot(path)
        assert current != baseline
        if attempt:
            assert current == committed, "replay changed committed financial records"
        committed = current
    check(committed)
    if dispatch:
        assert dispatch.call_count == sent + 1

    # Reopen from disk and verify that new ledger entries are actually projectable.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if "cv_credit_history" in committed:
            previous = {row[0] for row in baseline.get("cv_credit_history", [])}
            for key, doc in db.execute("SELECT event_id, document FROM cv_credit_history"):
                if key in previous or json.loads(doc).get("kind") == "reconciliation_required":
                    continue
                status = synchronize(store=Store(path), graph=Graph(), event_id=key)
                assert status["provenance_status"] == "synchronized"


@pytest.fixture
def purchase(billing_client, monkeypatch, tmp_path):
    store = Store()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    cycles.CycleStore(store).initialize()
    provider = CaptureProvider()
    provider.create_checkout = Mock(wraps=provider.create_checkout)
    provider.request_refund = Mock(return_value={"refund_id": "re92"})
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    account = dict(customer_account_id=ACCOUNT_ID)
    post = billing_client.post
    offer = post("/credit-quotes", json=dict(**account, package_id="uad-credits-500"))
    assert offer.status_code == 201
    quote = offer.json()["quote_id"]

    def accept():
        return post(f"/credit-quotes/{quote}/accept", json=account)

    def checkout():
        return post("/credit-checkouts", json=dict(**account, quote_id=quote),
                    headers={"Idempotency-Key": "checkout-92"})

    def prepare():
        assert accept().is_success
        result = checkout()
        assert result.is_success, result.text
        order = result.json()
        return dict(**account, merchant_environment=provider.merchant_environment,
                    merchant_account_id=provider.merchant_account_id, payment_id="pi92",
                    purchase_id=order["purchase_id"], currency="USD", checkout_id=order["checkout_id"])

    def capture(order, amount=210000):
        return post("/payment-notifications", content=json.dumps(dict(
            **order, event_id="capture92", status="captured", amount_cents=amount)),
            headers={"Payment-Signature": "synthetic-verified-r3s1"})

    return SimpleNamespace(store=store, provider=provider, accept=accept, checkout=checkout,
                           prepare=prepare, capture=capture, client=billing_client)


@pytest.mark.parametrize("action,marker", [
    ("accept quote", "update credit_purchase_quotes"),
    ("reserve keyed checkout", "insert into credit_checkout_requests"),
    ("confirm captured purchase", "insert into payment_credit_issuances"),
    ("record capture mismatch", "insert into payment_reconciliation_cases"),
])
def test_purchase(purchase, monkeypatch, action, marker):
    p = purchase
    dispatch = None
    if action == "accept quote":
        op = p.accept
    elif action == "reserve keyed checkout":
        assert p.accept().is_success
        op, dispatch = p.checkout, p.provider.create_checkout
    else:
        order = p.prepare()
        op = lambda: p.capture(order, 210001 if "mismatch" in action else 210000)

    def check(rows):
        assert len(rows[marker.split()[-1]]) == 1
        if action == "accept quote":
            assert json.loads(rows["credit_purchase_quotes"][0][-1])["status"] == "accepted"
        if dispatch:
            assert len(rows["credit_purchases"]) == 1
        assert cycles.CycleStore(p.store).available_credits(ACCOUNT_ID) == (
            500 if action == "confirm captured purchase" else 0)

    exercise(p.store, monkeypatch, op, marker, check, dispatch)


@pytest.mark.parametrize("action,marker,balance", [
    ("reserve refund", "insert into credit_refunds", 490),
    ("confirm refund", "update credit_refunds", 490),
    ("release failed refund", "update credit_refunds", 500),
    ("open dispute", "insert into credit_disputes", 0),
    ("retain disputed payment", "update credit_disputes", 500),
    ("reverse disputed payment", "update credit_disputes", 0),
    ("transfer failed refund hold", "update credit_disputes", 0),
])
def test_refund_or_dispute(purchase, monkeypatch, action, marker, balance):
    p = purchase
    facts = p.prepare()
    assert p.capture(facts).is_success
    lot = snapshot(p.store.path)["cv_credit_lots"][0][0]

    def hold():
        return credits.request_credit_refund(
            store=p.store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
            purchase_id=facts["purchase_id"], lot_id=lot, quantity=10,
            idempotency_key="refund92", provider=p.provider)

    def dispute(status):
        return credits.apply_verified_dispute(p.store, dict(
            **facts, dispute_id="dp92", event_id=status, amount_cents=210000,
            event_type="dispute.opened" if status == "open" else "dispute.resolved", status=status))

    def refund():
        success = action == "confirm refund"
        event = dict(**facts, refund_id="re92", event_id="refund_evt92", amount_cents=4200,
                     idempotency_key="refund92")
        if success:
            return credits.complete_verified_refund(p.store, dict(
                **event, event_type="refund.succeeded", status="succeeded"))
        return credits.reconcile_verified_refund(p.store, dict(
            **event, event_type="refund.failed", status="failed", definitive=True, refunded_cents=0))

    if "refund" in action and action != "reserve refund":
        hold()
    if "disputed" in action or "transfer" in action:
        dispute("open")
    op = {"reserve refund": hold, "open dispute": lambda: dispute("open"),
          "retain disputed payment": lambda: dispute("retained"),
          "reverse disputed payment": lambda: dispute("reversed")}.get(action, refund)
    prior = len(snapshot(p.store.path)["cv_credit_history"])

    def check(rows):
        assert cycles.CycleStore(p.store).available_credits(ACCOUNT_ID) == balance
        assert len(rows["cv_credit_history"]) > prior
        assert len(rows[marker.split()[-1]]) == 1

    exercise(p.store, monkeypatch, op, marker, check,
             p.provider.request_refund if action == "reserve refund" else None)


@pytest.mark.parametrize("route", ["activate invitation", "grant verified signup credits"])
def test_grant(customer, monkeypatch, route):
    client, ledger, _ = customer
    store = ledger.store
    if route == "activate invitation":
        invitation = invites.issue_customer_invitation(
            store, recipient_email=EMAIL, recipient_name=DETAILS["display_name"],
            issued_by="authorized-admin", now=datetime.now(timezone.utc),
            terms=invites.CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)))
        url = "/invitations/activate"
        data = dict(**DETAILS, invitation_id=invitation.invitation_id,
                    activation_code=invitation.activation_code)
    else:
        state = main.app.state
        monkeypatch.setattr(state, "introductory_offer", None, raising=False)
        monkeypatch.setattr(state, "_introductory_offer_versions", {}, raising=False)
        main.configure_introductory_offer(main.app, dict(
            version="offer92", grant_credits=7, eligibility="verified_appraiser", expiration="never"))
        lookup = Mock(return_value=dict(license_number="0008521", issuing_state="CO", status="active",
                                        name=DETAILS["display_name"], record_reference="urn:asc:92"))
        monkeypatch.setattr(state, "asc_registry", SimpleNamespace(lookup=lookup), raising=False)
        url = "/account/setup"
        data = {"user_data": dict(**DETAILS, account_type="solo", license_number="0008521", issuing_state="CO")}

    def op():
        return client.post(url, json=data, headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"})

    def check(rows):
        assert len(rows["cv_credit_history"]) == len(rows["cv_credit_lots"]) == 1
        assert rows["cv_credit_lots"][0][-1] == 7

    exercise(store, monkeypatch, op, "insert into cv_credit_history", check)


@pytest.mark.parametrize("action,table", [
    ("refresh payout arrangement", "merchant_payout_arrangements"),
    ("reconcile payout", "merchant_payouts"),
    ("save readiness verification", "production_verification_reports"),
])
def test_merchant(billing_client, monkeypatch, action, table):
    store = Store()
    scope = dict(merchant_environment="sandbox", merchant_account_id="merchant92")
    arrangement = dict(status="confirmed", provider="stripe", destination_id="bank92", currency="USD")
    provider = SimpleNamespace(**scope, payout_arrangement=lambda destination: arrangement,
                               payout_transactions=lambda payout: [
                                   dict(id="txn92", type="adjustment", amount=500, fee=0, net=500)])
    refresh = lambda: main._refresh_payout_arrangement(provider, "bank92")
    if action == "refresh payout arrangement":
        op = refresh
    elif action == "reconcile payout":
        refresh()
        event = dict(**scope, payout_id="po92", event_id="evt92", payout_status="paid",
                     destination_id="bank92", currency="USD", payout_cents=500)
        op = lambda: payouts.reconcile_payout(store, provider, event)
    else:
        with store.connection() as db:
            db.execute("CREATE TABLE production_verification_approvals (procedure_id TEXT PRIMARY KEY, document TEXT)")
            approval = dict(procedure_id="proc92", approved_by="tester", status="approved",
                            merchant_environment="production", merchant_account_id="synthetic",
                            purchase_id="purchase92", payout_id="po92")
            db.execute("INSERT INTO production_verification_approvals VALUES (?,?)", ("proc92", json.dumps(approval)))
        op = lambda: payouts.record_production_verification(store, procedure_id="proc92")

    def check(rows):
        assert len(rows[table]) == 1
        if action == "reconcile payout":
            graph = Graph()
            payouts.project_reconciled_payout(store=Store(store.path), graph=graph, **scope, payout_id="po92")
            assert len(graph) > 0

    exercise(store, monkeypatch, op, "insert into " + table, check)


@pytest.mark.parametrize("action,marker", [
    ("accept paid validation", "insert into cv_requests"),
    ("resume retained submission", "insert into cv_requests"),
    ("save successful validation", "insert into cv_results"),
    ("compensate failed validation", "update cv_attempts"),
])
def test_validation(purchase, monkeypatch, action, marker):
    p = purchase
    with p.store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)", (ACCOUNT_ID, USER_ID))
    state = main.app.state
    monkeypatch.setattr(state, "configuration_file", cycles.ROOT / "config/configuration.ttl")
    monkeypatch.setattr(state, "pending_submission_policy", dict(
        enabled=True, version="it92", retention_seconds=3600,
        max_report_bytes=1024 * 1024, max_account_bytes=2 * 1024 * 1024), raising=False)
    monkeypatch.setattr(state, "pending_submission_key", AESGCM.generate_key(bit_length=256), raising=False)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    report = manifest.parent / json.loads(manifest.read_text(encoding="utf-8-sig"))["report_path"]
    account = dict(customer_account_id=ACCOUNT_ID)
    payload = dict(**account, package_name=report.name, xml_text=report.read_text(encoding="utf-8-sig"))
    url = "/validation-cycles"
    resume = action.startswith("resume")
    if resume:
        result = p.client.post(url, params=account, json=payload, headers={"Idempotency-Key": "upload92"})
        assert result.status_code == 402, result.text
        url = f"/pending-submissions/{result.json()['pending_submission_id']}/resume"
        payload = account
    assert p.capture(p.prepare()).is_success
    failed = action.startswith("compensate")
    if failed:
        monkeypatch.setattr(cycles.validation_service, "validate", Mock(side_effect=RuntimeError("offline")))
    elif action.startswith("save"):
        # Reuse the engine output for the identical report across isolated fault runs.
        validate = cycles.validation_service.validate
        cached = {}

        def validate_once(request):
            key = (request.package_name, request.xml_text)
            if key not in cached:
                cached[key] = validate(request)
            return cached[key]

        monkeypatch.setattr(cycles.validation_service, "validate", validate_once)

    def op():
        return p.client.post(url, params=account, json=payload, headers={"Idempotency-Key": "validate92"})

    def check(rows):
        assert len(rows["cv_attempts"]) == len(rows["cv_requests"]) == 1
        attempt = json.loads(rows["cv_attempts"][0][-1])
        assert attempt["state"] == ("failed" if failed else "completed"), (
            action, "original request replay left attempt", attempt["state"],
            "available credits", cycles.CycleStore(p.store).available_credits(ACCOUNT_ID))
        assert len(rows.get("cv_results", [])) == int(not failed)
        assert cycles.CycleStore(p.store).available_credits(ACCOUNT_ID) == (500 if failed else 499)
        assert len(rows["cv_credit_history"]) == (3 if failed else 2)

    exercise(p.store, monkeypatch, op, marker, check, terminal=failed or action.startswith("save"),
             accepted=(200, 201, 503) if failed else (200, 201))
