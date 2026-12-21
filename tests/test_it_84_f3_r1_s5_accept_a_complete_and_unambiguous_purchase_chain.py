"""IT-84F3R1S5. Accept a complete and unambiguous purchase chain."""
import json

from rdflib import Graph, Literal, RDF

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN, snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def test_accept_a_complete_and_unambiguous_purchase_chain(billing_client, tmp_path, monkeypatch):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    CycleStore(store).initialize()
    provider = CaptureProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id})
    assert checkout.status_code == 201
    order = checkout.json()
    event = dict(**account, event_id="evt_IT84", payment_id="pi_IT84", status="captured",
                 purchase_id=order["purchase_id"], checkout_id=order["checkout_id"],
                 merchant_environment=provider.merchant_environment,
                 merchant_account_id=provider.merchant_account_id,
                 amount_cents=210000, currency="USD", card_number="4242424242424242",
                 secret="sk_test_synthetic_IT84")
    response = billing_client.post("/payment-notifications", content=json.dumps(event),
                                   headers={"Payment-Signature": "synthetic-verified-r3s1"})
    assert response.status_code == 200, response.text
    before = snapshot(store)
    (event_id, document), = before["cv_credit_history"]
    issued = json.loads(document)
    assert issued["kind"] == "purchased_credits_issued"
    assert issued["quantity"] == quote["quantity"] == 500
    assert issued["purchase_id"] == order["purchase_id"]
    assert issued["payment_id"] == event["payment_id"]

    graph = Graph()
    validation_credits.project_purchased_credit_issuance(store=store, event_id=event_id, graph=graph)
    issuance, = graph.subjects(RDF.type, FIN.PurchasedCreditIssuance)
    purchase, = graph.objects(issuance, FIN.purchase)
    assert set(graph.objects(purchase, FIN.purchaseId)) == {Literal(issued["purchase_id"])}

    assert (purchase, RDF.type, FIN.CreditPurchase) in graph
    owner, = graph.objects(purchase, FIN.account)
    payment, = graph.objects(purchase, FIN.payment)
    accepted_quote, = graph.objects(purchase, FIN.acceptedQuote)
    assert set(graph.objects(owner, FIN.accountId)) == {Literal(ACCOUNT_ID)}
    assert set(graph.objects(payment, FIN.paymentId)) == {Literal(issued["payment_id"])}
    assert set(graph.objects(accepted_quote, FIN.quoteId)) == {Literal(quote_id)}
    original = set(graph)

    report = validation_credits.reconcile_credit_provenance(
        store=store, graph=graph, customer_account_id=ACCOUNT_ID,
    )
    assert report["discrepancies"] == []
    assert report["ledger_available"] == report["rdf_available"] == 500
    assert set(graph) == original
    assert snapshot(store) == before

    view = validation_credits.inspect_credit_provenance(
        store=store, graph=graph, customer_account_id=ACCOUNT_ID, user_id=USER_ID,
    )
    assert view["freshness"] == "current"
    assert view["discrepancies"] == []
    recorded, = view["events"]
    assert recorded["event_id"] == event_id
    assert recorded["purchase_id"] == issued["purchase_id"]
    assert set(graph) == original
    assert snapshot(store) == before
