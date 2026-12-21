"""IT-84R3S2. Repair a credit-origin link with an attributable correction record.

Proposed internal contract returns the correction ID and records before/after
evidence in RDF, separate from immutable SQLite financial history.
"""
import json

import pytest
from rdflib import Graph, Literal, RDF, URIRef

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CreditRepository, CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN, snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


@pytest.mark.parametrize("damage", ["missing", "incorrect"])
def test_correct_a_provenance_discrepancy_with_traceability(billing_client, tmp_path, monkeypatch, damage):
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

    # Rule 1 supplies the expected materialized graph independently of reconciliation.
    expected = Graph()
    validation_credits.project_purchased_credit_issuance(store=store, event_id=event_id, graph=expected)
    issuance, = expected.subjects(RDF.type, FIN.PurchasedCreditIssuance)
    validation_credits.project_credit_change(store=store, event_id=debit_id, graph=expected)
    debit, = expected.subjects(RDF.type, FIN.CreditChange)
    assert (debit, FIN.creditOrigin, issuance) in expected

    assert (issuance, FIN.creditQuantity, Literal(500)) in expected
    assert (debit, FIN.creditQuantity, Literal(1)) in expected
    assert (debit, FIN.availableDelta, Literal(-1)) in expected

    graph = Graph() + expected
    graph.remove((debit, FIN.creditOrigin, issuance))
    wrong = URIRef("urn:test:unrelated-issuance")
    if damage == "incorrect":
        graph.add((debit, FIN.creditOrigin, wrong))
    damaged = set(graph)

    def reconcile():
        return validation_credits.reconcile_credit_provenance(
            store=store, graph=graph, customer_account_id=ACCOUNT_ID,
        )

    finding, = reconcile()["discrepancies"]
    assert finding["kind"] == "conflicting" and finding["event_id"] == debit_id
    assert set(graph) == damaged
    correct = getattr(validation_credits, "correct_credit_provenance", None)
    assert callable(correct), "IT-84R3S2: missing traceable provenance correction"

    def repair(operator):
        return correct(
            store=store, graph=graph, customer_account_id=ACCOUNT_ID, operator_id=operator,
            authorize=lambda actor, account: actor == "operator-84" and account == ACCOUNT_ID,
            discrepancy=finding, predicate=FIN.creditOrigin,
        )

    with pytest.raises(PermissionError):
        repair("unauthorized")
    assert set(graph) == damaged
    assert snapshot(store) == committed

    audit = repair("operator-84")
    assert isinstance(audit, URIRef)
    assert (audit, RDF.type, FIN.ProvenanceCorrection) in graph
    assert (audit, FIN.correctedEvent, debit) in graph
    assert (audit, FIN.operatorId, Literal("operator-84")) in graph
    assert (audit, FIN.correctedPredicate, FIN.creditOrigin) in graph
    assert (audit, FIN.discrepancyKind, Literal(damage)) in graph
    assert set(graph.objects(audit, FIN.previousValue)) == ({wrong} if damage == "incorrect" else set())
    assert set(graph.objects(audit, FIN.correctedValue)) == {issuance}
    assert set(graph.objects(debit, FIN.creditOrigin)) == {issuance}
    assert set(graph.subjects(FIN.ledgerEventId, Literal(debit_id))) == {debit}
    assert set(expected) <= set(graph)
    assert reconcile()["discrepancies"] == []
    assert snapshot(store) == committed
    assert CycleStore(store).available_credits(ACCOUNT_ID) == 499
    assert provider.verified == [event]
