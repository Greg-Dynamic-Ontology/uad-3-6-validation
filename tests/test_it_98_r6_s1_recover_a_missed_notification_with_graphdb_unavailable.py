"""IT-98R6S1. Recover a missed payment notification while RDF publication is offline."""
import json
import socket
import sqlite3

import httpx
import pytest
from rdflib import Graph, Literal, Namespace, RDF

from app.adapters.customer_validation_store import CustomerValidationStore
from app.adapters.stripe_checkout import _StripeCheckout
from app.services.account_cycle_validation import CycleStore
from app.services.validation_credits import recover_credit_publications
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


class RecoveringDestination:
    repository_url = "https://graph.example.test/repositories/it98"
    graph_iri = "urn:uad:test:it98:financial"

    def __init__(self):
        self.graph = Graph()
        self.available = False
        self.outages = self.writes = 0

    def retrieve(self):
        if not self.available:
            self.outages += 1
            raise ConnectionError("Simulated GraphDB outage")
        return self.graph

    def apply_change(self, *, additions, removals, actor_id):
        assert self.available and not removals
        self.writes += 1
        self.graph += additions


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
def test_recover_a_missed_notification_with_graphdb_unavailable(sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("External connection attempted during simulated capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, calls = sandbox
    ledger = CycleStore()
    ledger.initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it98-r6-s1-order"},
    )
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["merchant_environment"] == mode == "production"
    assert pending["merchant_account_id"] == merchant
    assert pending["status"] == "pending" and _credits() == ([], [])
    (form, _), = [call for call in calls if call != "account"]
    session = {
        "object": "checkout.session", "id": pending["checkout_id"], "mode": "payment",
        "client_reference_id": form["client_reference_id"][0], "livemode": True,
        "status": "complete", "payment_status": "paid", "payment_intent": "pi_IT98Recovered",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }
    before = ledger.available_credits(ACCOUNT_ID)
    destination = RecoveringDestination()
    transport = _StripeCheckout.transport
    lookups = []

    def respond(request):
        if request.url.path == f"/v1/checkout/sessions/{session['id']}":
            assert request.method == "GET" and request.url.host == "api.stripe.com"
            lookups.append(session["id"])
            return httpx.Response(200, json=session)
        return transport.handle_request(request)

    def recover():
        return recover_credit_publications(
            store=CustomerValidationStore(ledger.store.path), destination=destination,
            customer_account_id=ACCOUNT_ID, operator_id="urn:uad:test:publisher",
            authorize=lambda actor, owner: actor == "urn:uad:test:publisher" and owner == ACCOUNT_ID,
        )

    # Observe transaction boundaries without retaining SQL values. An unacknowledged
    # history event is the durable publication request used by IT-94 recovery.
    connect = sqlite3.connect
    committed = []

    def observe(*args, **kwargs):
        db = connect(*args, **kwargs)
        writes = set()

        def trace(sql):
            statement = " ".join(sql.lower().split())
            if statement.startswith(("begin", "rollback")):
                writes.clear()
            elif statement.startswith("commit"):
                committed.append(writes.copy())
                writes.clear()
            elif statement.startswith(("insert into ", "update ")):
                for table in ("credit_purchases", "payment_credit_issuances", "cv_credit_lots", "cv_credit_history"):
                    if statement.startswith((f"insert into {table}", f"update {table} ")):
                        writes.add(table)

        db.set_trace_callback(trace)
        return db

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    with monkeypatch.context() as capture:
        capture.setattr(sqlite3, "connect", observe)
        response = billing_client.post(
            f"/credit-purchases/{purchase_id}/reconcile", json=account,
            headers={"Origin": str(billing_client.base_url).rstrip("/")},
        )
    assert response.is_success and lookups == [session["id"]]
    assert {"credit_purchases", "payment_credit_issuances", "cv_credit_lots", "cv_credit_history"} in committed
    paid = _read_purchase(purchase_id)
    assert paid["status"] == "paid" and paid["payment_id"] == session["payment_intent"]
    lots, history = _credits()
    assert len(lots) == len(history) == 1
    lot_id, owner, payment_id, remaining = lots[0]
    assert (owner, payment_id, remaining) == (ACCOUNT_ID, paid["payment_id"], quote["quantity"])
    event_id, document = history[0]
    assert json.loads(document)["lot_id"] == lot_id
    assert ledger.available_credits(ACCOUNT_ID) == before + quote["quantity"]

    offline_result = recover()
    assert offline_result["pending"] == 1 and destination.outages > 0
    assert not destination.graph and destination.writes == 0
    destination.available = True
    first = recover()
    assert first["synchronized"] == 1 and first["pending"] == 0
    published = set(destination.graph)
    assert recover()["total"] == 0
    assert destination.writes == 1 and set(destination.graph) == published
    fin = Namespace("https://dynamicontology.com/uad36/financial#")
    graph = destination.graph
    purchase, = graph.subjects(RDF.type, fin.CreditPurchase)
    grant, = graph.subjects(RDF.type, fin.PurchasedCreditIssuance)
    assert graph.value(purchase, fin.purchaseId) == Literal(purchase_id)
    assert graph.value(grant, fin.purchase) == purchase
    assert graph.value(grant, fin.lotId) == Literal(lot_id)
    assert graph.value(grant, fin.ledgerEventId) == Literal(event_id)
    assert graph.value(grant, fin.creditQuantity) == Literal(quote["quantity"])
    assert _read_purchase(purchase_id) == paid and _credits() == (lots, history)
    assert ledger.available_credits(ACCOUNT_ID) == before + quote["quantity"]
