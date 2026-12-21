"""IT-84F3R1S4. Reject a substituted purchase without exposing the other account."""
import json

from rdflib import Graph, Literal, RDF, URIRef

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN, snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def test_reject_a_substituted_purchase_from_a_different_account(billing_client, tmp_path, monkeypatch):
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

    def inspect():
        return validation_credits.inspect_credit_provenance(
            store=store, graph=graph, customer_account_id=ACCOUNT_ID, user_id=USER_ID,
        )

    # B's derived evidence is present before the substitution. Only the link changes.
    other_account = URIRef("urn:private-b:account")
    other_purchase = URIRef("urn:private-b:purchase")
    other_payment = URIRef("urn:private-b:payment")
    graph.add((other_account, RDF.type, FIN.CustomerAccount))
    graph.add((other_account, FIN.accountId, Literal("private-b-account")))
    graph.add((other_purchase, RDF.type, FIN.CreditPurchase))
    graph.add((other_purchase, FIN.account, other_account))
    graph.add((other_purchase, FIN.purchaseId, Literal("private-b-purchase")))
    graph.add((other_purchase, FIN.payment, other_payment))
    graph.add((other_payment, RDF.type, FIN.ProviderPayment))
    graph.add((other_payment, FIN.paymentId, Literal("private-b-payment")))

    baseline = inspect()
    assert baseline["freshness"] == "current"
    assert baseline["discrepancies"] == []
    graph.set((issuance, FIN.purchase, other_purchase))
    assert set(graph.objects(issuance, FIN.purchase)) == {other_purchase}
    changed = set(graph)

    report = validation_credits.reconcile_credit_provenance(
        store=store, graph=graph, customer_account_id=ACCOUNT_ID,
    )
    assert set(graph) == changed
    assert snapshot(store) == before
    view = inspect()
    assert set(graph) == changed
    assert snapshot(store) == before
    assert "private-b" not in json.dumps([report, view])
    assert view["events"] == baseline["events"]
    assert report["ledger_available"] == report["rdf_available"] == 500
    assert view["freshness"] != "current"
    assert any(
        issue["kind"] == "conflicting" and issue.get("event_id") == event_id
        and issue.get("field") == "purchase"
        for issue in report["discrepancies"]
    ), f"Expected a purchase link conflict for issuance {event_id}, got {report['discrepancies']}"
