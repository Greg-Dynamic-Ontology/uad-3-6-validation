"""IT-84R1S1. Which committed purchase and payment funded this issuance?

Proposed read-only projection into a caller-owned, isolated RDF graph.
No GraphDB writes or production financial storage policy are implied.
"""
import json

from rdflib import Graph, Literal, Namespace, RDF, URIRef

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id
FIN = Namespace("https://dynamicontology.com/uad36/financial#")


def snapshot(store):
    with store.connection() as db:
        return {table: list(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid")))
                for table in ("credit_purchases", "payment_credit_issuances",
                              "cv_credit_lots", "cv_credit_history")}


def test_represent_a_purchased_credit_issuance_in_rdf(billing_client, tmp_path, monkeypatch):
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

    project = getattr(validation_credits, "project_purchased_credit_issuance", None)
    assert callable(project), "IT-84R1S1: missing purchased-credit RDF projection"
    graph = Graph()
    project(store=store, event_id=event_id, graph=graph)

    def one(subject, predicate):
        value, = graph.objects(subject, predicate)
        return value

    issuance, = graph.subjects(RDF.type, FIN.PurchasedCreditIssuance)
    assert one(issuance, FIN.ledgerEventId) == Literal(event_id)
    assert one(issuance, FIN.creditQuantity) == Literal(500)
    assert one(issuance, FIN.lotId) == Literal(issued["lot_id"])
    purchase = one(issuance, FIN.purchase)
    customer = one(purchase, FIN.account)
    payment = one(purchase, FIN.payment)
    accepted_quote = one(purchase, FIN.acceptedQuote)
    nodes = {issuance, purchase, customer, payment, accepted_quote}
    assert len(nodes) == 5 and all(isinstance(node, URIRef) for node in nodes)
    assert one(customer, FIN.accountId) == Literal(ACCOUNT_ID)
    assert one(purchase, FIN.purchaseId) == Literal(order["purchase_id"])
    assert one(accepted_quote, FIN.quoteId) == Literal(quote_id)
    assert one(accepted_quote, FIN.catalogVersion) == Literal(quote["catalog_version"])
    assert one(payment, FIN.paymentId) == Literal(event["payment_id"])
    assert one(payment, FIN.amountCents) == Literal(210000)
    assert one(payment, FIN.currency) == Literal("USD")
    assert not list(graph.objects(payment, FIN.creditQuantity))
    assert not list(graph.objects(issuance, FIN.amountCents))
    serialized = graph.serialize(format="nt")
    for sensitive in (event["secret"], event["card_number"], "synthetic-verified-r3s1",
                      order["checkout_url"]):
        assert sensitive not in serialized

    rebuilt = Graph()
    project(store=CustomerValidationStore(store.path), event_id=event_id, graph=rebuilt)
    assert set(rebuilt) == set(graph), "RDF identities must survive a fresh projection"
    assert snapshot(store) == before, "Projection must not issue credits or rewrite evidence"
