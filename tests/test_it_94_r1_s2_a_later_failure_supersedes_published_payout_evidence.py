"""IT-94R1S2. A signed failure supersedes the paid projection after restart."""
import hashlib
import hmac
import json
import socket
import time
from unittest.mock import Mock

from rdflib import Graph, Literal, RDF

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import merchant_payouts
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, MERCHANT_ACCOUNT_ID, SESSION, billing_client, sandbox as configured_sandbox,
)
from tests.test_it_82_r2_s4_distinguish_payout_failure_from_captured_customer_payment import (
    DESTINATION, sandbox,
)
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN


def test_a_later_failure_supersedes_published_payout_evidence(sandbox, billing_client, monkeypatch):
    calls, writes = sandbox

    def offline(*args, **kwargs):
        raise AssertionError("No external network access during sandbox capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={
        **account, "package_id": "uad-credits-500",
    })
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id},
                                   headers={"Idempotency-Key": "it82-payout-order"})
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["checkout_id"] == SESSION and pending["status"] == "pending"
    assert _credits() == ([], [])
    form, = [data for kind, data, _ in calls if kind == "checkout"]
    session = {
        "object": "checkout.session", "id": SESSION, "mode": "payment",
        "client_reference_id": form["client_reference_id"][0],
        "livemode": False, "status": "complete", "payment_status": "paid",
        "payment_intent": "pi_IT82Capture", "amount_total": quote["price_cents"],
        "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }

    timestamp = int(time.time())

    def notify(event_id, event_type, data):
        raw = json.dumps(dict(id=event_id, object="event", type=event_type,
                              created=timestamp, livemode=False, data=data)).encode()
        digest = hmac.new(b"whsec_IT82Synthetic", str(timestamp).encode() + b"." + raw,
                          hashlib.sha256).hexdigest()
        return billing_client.post(
            "/payment-notifications", content=raw,
            headers={"Content-Type": "application/json",
                     "Stripe-Signature": f"t={timestamp},v1={digest}"},
        )

    capture = notify("evt_IT82Paid", "checkout.session.completed", {"object": session})
    assert capture.is_success, capture.text
    paid = _read_purchase(purchase_id)
    assert paid["status"] == "paid" and paid["payment_id"] == session["payment_intent"]
    issued = _credits()
    assert len(issued[0]) == len(issued[1]) == 1
    assert issued[0][0][-1] == quote["quantity"] == 500

    payout = dict(object="payout", id="po_IT82Problem", automatic=True, livemode=False,
                  destination=DESTINATION, currency="usd", amount=205679, status="failed",
                  arrival_date=timestamp + 4 * 86400)
    store = CustomerValidationStore()
    scope = dict(merchant_environment="sandbox", merchant_account_id=MERCHANT_ACCOUNT_ID)
    provider = Mock(**scope)
    provider.payout_transactions.return_value = [
        dict(id="txn_94", type="charge", source="ch_94", amount=210000, fee=4321, net=205679)
    ]
    paid["merchant_settlement"] = dict(
        balance_transaction_id="txn_94", charge_id="ch_94", payment_id=paid["payment_id"],
        gross_cents=210000, fee_cents=4321, net_cents=205679, currency="USD",
    )
    with store.connection() as db:
        db.execute("UPDATE credit_purchases SET document=? WHERE purchase_id=?",
                   (json.dumps(paid), purchase_id))
    initial = dict(**scope, payout_id=payout["id"], event_id="evt_94Paid", payout_status="paid",
                   destination_id=DESTINATION, currency="USD", payout_cents=payout["amount"])
    assert merchant_payouts.reconcile_payout(store, provider, initial) == "reconciled"

    def recover(graph):
        merchant_payouts.recover_payout_provenance(
            store=CustomerValidationStore(store.path), graph=graph, **scope,
            operator_id="operator94", authorize=lambda actor, env, merchant: (
                actor, env, merchant) == ("operator94", "sandbox", MERCHANT_ACCOUNT_ID),
        )

    graph = Graph()
    recover(graph)
    deposit, = graph.subjects(RDF.type, FIN.MerchantPayout)
    proof, = graph.objects(deposit, FIN.reconciliation)
    assert (proof, FIN.providerEventId, Literal(initial["event_id"])) in graph
    original = set(graph.triples((proof, None, None)))

    payout["failure_code"] = "account_closed"
    response = notify("evt_94Failed", "payout.failed", {"object": payout})
    assert response.is_success, response.text
    with store.connection() as db:
        (document,), = db.execute("SELECT document FROM merchant_payouts")
    saved = json.loads(document)
    assert saved["payout_status"] == "failed" and saved["event_id"] == "evt_94Failed"
    assert saved["prior_evidence"][-1]["purchase_ids"] == [purchase_id]

    restarted = Graph().parse(data=graph.serialize(format="nt"), format="nt")
    recover(restarted)
    assert _read_purchase(purchase_id) == paid and _credits() == issued
    assert writes == ["/v1/checkout/sessions"]
    assert (deposit, FIN.reconciliation, None) not in restarted, (
        "Recovered payout still presents the superseded paid reconciliation as current"
    )
    assert (deposit, FIN.priorReconciliation, proof) in restarted
    assert original <= set(restarted)
    failure, = restarted.objects(deposit, FIN.currentFailure)
    assert (failure, FIN.providerEventId, Literal(saved["event_id"])) in restarted
    assert (failure, FIN.failureCode, Literal("account_closed")) in restarted
