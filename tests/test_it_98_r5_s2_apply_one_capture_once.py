"""IT-98R5S2. One SQLite grant and one derived RDF issuance per captured payment."""
import hmac
import json
import socket
import time

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest
from rdflib import Graph, Literal, Namespace, RDF

from app.adapters.stripe_checkout import _StripeCheckout
from app.services.validation_credits import project_purchased_credit_issuance

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
@pytest.mark.parametrize("delivery", [
    "same-event", "distinct-events", "concurrent-webhook-reconciliation", "older-unpaid",
])
def test_apply_one_capture_once(sandbox, billing_client, monkeypatch, delivery):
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
        headers={"Idempotency-Key": "it98-r5-s2-order"},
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
        "status": "complete", "payment_status": "paid", "payment_intent": "pi_IT98Once",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }
    before = ledger.available_credits(ACCOUNT_ID)
    timestamp = int(time.time())

    def notify(event_id="evt_IT98Once", *, older=False):
        event = {
            "id": event_id, "object": "event", "type": "checkout.session.completed",
            "created": timestamp - 60 if older else timestamp, "livemode": True,
            "account": merchant, "data": {"object": {**session, "payment_status": "unpaid" if older else "paid"}},
        }
        raw = json.dumps(event).encode()
        stamp = str(int(time.time()))
        digest = hmac.digest(b"whsec_IT98live", stamp.encode() + b"." + raw, "sha256").hex()
        return billing_client.post(
            "https://testserver/payment-notifications", content=raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": f"t={stamp},v1={digest}"},
        )

    if delivery == "concurrent-webhook-reconciliation":
        transport = _StripeCheckout.transport
        lookups = []

        def respond(request):
            if request.url.path == f"/v1/checkout/sessions/{session['id']}":
                assert request.method == "GET" and request.url.host == "api.stripe.com"
                lookups.append(session["id"])
                return httpx.Response(200, json=session)
            return transport.handle_request(request)

        monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
        start = Barrier(2, timeout=10)

        def reconcile():
            start.wait()
            return billing_client.post(
                f"/credit-purchases/{purchase_id}/reconcile", json=account,
                headers={"Origin": str(billing_client.base_url).rstrip("/")},
            )

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(reconcile)
            start.wait()
            first = notify()
            second = future.result(timeout=20)
        assert first.is_success, f"Webhook returned HTTP {first.status_code}"
        assert second.is_success, f"Production reconciliation returned HTTP {second.status_code}"
        assert lookups == [session["id"]]
    else:
        assert notify().is_success
        assert _read_purchase(purchase_id)["status"] == "paid"
        assert ledger.available_credits(ACCOUNT_ID) == before + quote["quantity"]
        if delivery == "same-event":
            assert notify().is_success
        elif delivery == "distinct-events":
            assert notify("evt_IT98Another").is_success
        else:
            assert notify("evt_IT98Older", older=True).is_success

    with ledger.store.connection() as db:
        order, = db.execute("SELECT document FROM credit_purchases").fetchall()
        claim, = db.execute("SELECT purchase_id, payment_id, lot_id FROM payment_credit_issuances").fetchall()
    paid = json.loads(order[0])
    assert paid["status"] == "paid" and paid["purchase_id"] == purchase_id
    assert paid["payment_id"] == session["payment_intent"]
    lots, history = _credits()
    assert len(lots) == len(history) == 1
    lot_id, owner, payment_id, remaining = lots[0]
    assert (owner, payment_id, remaining) == (ACCOUNT_ID, paid["payment_id"], quote["quantity"])
    assert tuple(claim) == (purchase_id, payment_id, lot_id)
    assert ledger.available_credits(ACCOUNT_ID) == before + quote["quantity"]

    event_id, document = history[0]
    assert json.loads(document)["kind"] == "purchased_credits_issued"
    graph = Graph()
    fin = Namespace("https://dynamicontology.com/uad36/financial#")
    project_purchased_credit_issuance(store=ledger.store, event_id=event_id, graph=graph)
    issuance, = graph.subjects(RDF.type, fin.PurchasedCreditIssuance)
    assert graph.value(issuance, fin.ledgerEventId) == Literal(event_id)
    assert graph.value(issuance, fin.lotId) == Literal(lot_id)
    assert graph.value(issuance, fin.creditQuantity) == Literal(quote["quantity"])
    purchase, = graph.objects(issuance, fin.purchase)
    assert graph.value(purchase, fin.purchaseId) == Literal(purchase_id)
    payment, = graph.objects(purchase, fin.payment)
    assert graph.value(payment, fin.paymentId) == Literal(payment_id)
