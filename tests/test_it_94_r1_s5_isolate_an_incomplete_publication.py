"""IT-94R1S5. Inspect a debit with only its identity visible, then recover twice."""
import json

from rdflib import Graph, Literal, RDF

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CreditRepository, CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN, snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def test_isolate_an_incomplete_publication(billing_client, tmp_path, monkeypatch):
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


    lot = validation_credits.ValidationCreditLot(
        issued["lot_id"], ACCOUNT_ID, issued["payment_id"], issued["quantity"],
    )
    with store.connection() as db:
        repo = CreditRepository(db, validation_cycle_id="cycle-replay-84")
        validation_credits.consume_validation_credit(lot, USER_ID, repo, repo)

    committed = snapshot(store)
    (_, _), (debit_id, debit_doc) = committed["cv_credit_history"]
    assert json.loads(debit_doc)["event_type"] == "validation_credit_consumed"
    assert CycleStore(store).available_credits(ACCOUNT_ID) == 499

    # Rule 1 supplies the expected materialized graph independently of recovery.
    expected = Graph()
    validation_credits.project_purchased_credit_issuance(store=store, event_id=event_id, graph=expected)
    issuance, = expected.subjects(RDF.type, FIN.PurchasedCreditIssuance)
    validation_credits.project_credit_change(store=store, event_id=debit_id, graph=expected)
    debit, = expected.subjects(RDF.type, FIN.CreditChange)
    assert (debit, FIN.creditOrigin, issuance) in expected

    graph = Graph()
    validation_credits.project_purchased_credit_issuance(store=store, event_id=event_id, graph=graph)
    identity = (debit, FIN.ledgerEventId, Literal(debit_id))
    graph.add(identity)
    partial = set(graph)
    assert set(graph.triples((debit, None, None))) == {identity}
    assert partial < set(expected)

    def inspect():
        original = set(graph)
        report = validation_credits.inspect_credit_provenance(
            store=store, graph=graph, customer_account_id=ACCOUNT_ID, user_id=USER_ID)
        assert set(graph) == original
        assert report["ledger_available"] == CycleStore(store).available_credits(ACCOUNT_ID) == 499
        assert snapshot(store) == committed
        return report

    before_recovery = inspect()
    assert before_recovery["freshness"] == "incomplete"
    assert any(issue.get("event_id") == debit_id for issue in before_recovery["discrepancies"])

    for _ in range(2):
        progress = validation_credits.recover_credit_provenance(
            store=CustomerValidationStore(store.path), graph=graph, customer_account_id=ACCOUNT_ID,
            operator_id="operator94", authorize=lambda actor, owner: (
                actor == "operator94" and owner == ACCOUNT_ID),
        )
        assert progress["synchronized"] == progress["total"] == 2
        assert progress["pending"] == 0
        assert set(graph) == set(expected)
        assert list(graph.subjects(FIN.ledgerEventId, Literal(debit_id))) == [debit]
        recovered = inspect()
        assert recovered["freshness"] == "current"
        assert recovered["discrepancies"] == []
        assert recovered["rdf_available"] == 499
        assert provider.verified == [event]
