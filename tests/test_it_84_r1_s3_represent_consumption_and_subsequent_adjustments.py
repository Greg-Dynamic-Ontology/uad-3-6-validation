"""IT-84R1S3. Project committed ledger changes without rewriting history."""
import json

from rdflib import Graph, Literal, RDF, URIRef

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_80_r4_s1_trace_balance_changes_to_originating_events import record
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN, snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def test_represent_consumption_and_subsequent_adjustments(billing_client, tmp_path, monkeypatch):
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


    # Seed historical facts only. Settlement/removal must not debit a held credit twice.
    lot = issued["lot_id"]
    expected = {}
    with store.connection() as db:
        def change(kind, operation, quantity, delta, original=None, **fields):
            if "event_type" not in fields:
                fields["kind"] = kind
            key = int(record(db, customer_account_id=ACCOUNT_ID, quantity=quantity, **fields))
            expected[key] = (kind, operation, quantity, delta, original)
            return key

        debit = change("validation_credit_consumed", "cycle-84", 1, -1,
                       event_type="validation_credit_consumed", actor_id=USER_ID,
                       validation_credit_lot_id=lot, validation_cycle_id="cycle-84")
        change("credit_adjustment", "adjust-84", 1, 1, debit, actor_id=USER_ID,
               adjustment_id="adjust-84", corrects_event_id=debit, lot_id=lot)
        origin = dict(lot_id=lot, issuance_event_id=event_id, payment_id=issued["payment_id"],
                      purchase_id=issued["purchase_id"], merchant_environment="sandbox",
                      merchant_account_id=provider.merchant_account_id)
        failed = dict(origin, idempotency_key="retry-84")
        reserved = change("refund_credits_held", "retry-84", 5, -5, status="held", **failed)
        change("refund_hold_released", "retry-84", 5, 5, reserved, status="failed",
               corrects_event_id=reserved, **failed)
        refund = dict(origin, idempotency_key="refund-84")
        hold = change("refund_credits_held", "refund-84", 10, -10, status="held", **refund)
        change("refund_completed", "refund-84", 10, 0, hold, status="completed",
               refund_id="provider-84", **refund)
        dispute = dict(origin, dispute_id="dispute-84")
        frozen = change("dispute_credits_held", "dispute-84", 490, -490, status="open", **dispute)
        change("dispute_credits_removed", "dispute-84", 490, 0, frozen,
               status="reversed", resolution_event_id="reversal-84", **dispute)
        db.execute("UPDATE cv_credit_lots SET remaining=0 WHERE lot_id=?", (lot,))

    before = snapshot(store)
    graph = Graph()
    validation_credits.project_purchased_credit_issuance(store=store, event_id=event_id, graph=graph)
    issuance, = graph.subjects(RDF.type, FIN.PurchasedCreditIssuance)
    customer, = graph.subjects(FIN.accountId, Literal(ACCOUNT_ID))
    project = getattr(validation_credits, "project_credit_change", None)
    assert callable(project), "IT-84R1S3: missing credit change RDF projection"

    nodes = {}
    for key, (kind, operation, quantity, delta, original) in expected.items():
        prior = set(graph)
        project(store=store, event_id=key, graph=graph)
        assert prior <= set(graph)
        node, = graph.subjects(FIN.ledgerEventId, Literal(key))
        assert isinstance(node, URIRef) and node not in nodes.values() and node != issuance
        nodes[key] = node
        assert (node, RDF.type, FIN.CreditChange) in graph
        for predicate, value in (
            (FIN.account, customer), (FIN.creditOrigin, issuance),
            (FIN.operationId, Literal(operation)), (FIN.changeKind, Literal(kind)),
            (FIN.creditQuantity, Literal(quantity)), (FIN.availableDelta, Literal(delta)),
        ):
            assert set(graph.objects(node, predicate)) == {value}
        links = {nodes[original]} if original else set()
        assert set(graph.objects(node, FIN.originalEvent)) == links

    prior = set(graph)
    for key in reversed(expected):
        project(store=CustomerValidationStore(store.path), event_id=key, graph=graph)
    assert set(graph) == prior
    assert snapshot(store) == before
