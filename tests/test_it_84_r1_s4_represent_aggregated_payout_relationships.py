"""IT-84R1S4. One deposit reconciles multiple purchases and signed adjustments."""
import json
from unittest.mock import Mock

import pytest
from rdflib import Graph, Literal, RDF, URIRef

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import merchant_payouts
from app.services.account_cycle_validation import CycleStore
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, MERCHANT_ACCOUNT_ID, billing_client,
)
from tests.test_it_82_r2_s2_record_the_approved_business_payout_arrangement import (
    DESTINATION, configured_sandbox, sandbox,
)
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN


def snapshot(store):
    with store.connection() as db:
        return {table: list(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid")))
                for table in ("merchant_payouts", "credit_purchases", "cv_credit_history",
                              "cv_credit_lots", "merchant_payout_arrangements")}


@pytest.mark.parametrize("sandbox", [DESTINATION], indirect=True)
def test_represent_aggregated_payout_relationships(billing_client, sandbox, tmp_path):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    CycleStore(store).initialize()
    payout_id = "po_IT82Aggregate"
    rows = []

    def add(kind, source, amount, fee):
        rows.append(dict(id=f"txn_IT82_{len(rows)}", object="balance_transaction",
                         type=kind, source=source, currency="usd", amount=amount,
                         fee=fee, net=amount-fee))

    with store.connection() as db:
        entry._initialize_purchases(db)
        for suffix, gross, fee in (("A", 50000, 1500), ("B", 210000, 6100)):
            add("charge", "ch_" + suffix, gross, fee)
            payment = "pi_" + suffix
            settlement = dict(payment_id=payment, charge_id="ch_" + suffix,
                              balance_transaction_id=rows[-1]["id"], currency="USD",
                              gross_cents=gross, fee_cents=fee, net_cents=gross-fee)
            purchase = dict(purchase_id="purchase-" + suffix, customer_account_id=ACCOUNT_ID,
                            merchant_environment="sandbox", merchant_account_id=MERCHANT_ACCOUNT_ID,
                            payment_id=payment, status="paid", merchant_settlement=settlement)
            db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                       (purchase["purchase_id"], ACCOUNT_ID, json.dumps(purchase)))
    add("refund", "re_IT82", -5000, 0)
    add("adjustment", "dp_IT82", -400, 0)

    scope = dict(merchant_environment="sandbox", merchant_account_id=MERCHANT_ACCOUNT_ID)
    provider = Mock(**scope)
    provider.payout_transactions.return_value = rows
    payout = dict(**scope, payout_id=payout_id, event_id="evt_aggregate84", payout_status="paid",
                  destination_id=DESTINATION, currency="USD", payout_cents=247000)
    assert merchant_payouts.reconcile_payout(store, provider, payout) == "reconciled"
    before = snapshot(store)
    evidence = json.loads(before["merchant_payouts"][0][-1])
    assert evidence["purchase_ids"] == ["purchase-A", "purchase-B"]
    assert evidence["difference_cents"] == 0

    project = getattr(merchant_payouts, "project_reconciled_payout", None)
    assert callable(project), "IT-84R1S4: missing aggregate payout RDF projection"
    graph = Graph()
    project(store=store, graph=graph, payout_id=payout_id, **scope)

    def one(subject, predicate):
        value, = graph.objects(subject, predicate)
        return value

    deposit, = graph.subjects(RDF.type, FIN.MerchantPayout)
    proof = one(deposit, FIN.reconciliation)
    assert (proof, RDF.type, FIN.PayoutReconciliation) in graph
    assert one(deposit, FIN.payoutId) == Literal(payout_id)
    assert one(deposit, FIN.currency) == Literal("USD")
    assert one(deposit, FIN.amountCents) == Literal(247000)
    assert one(proof, FIN.providerEventId) == Literal("evt_aggregate84")
    for predicate, cents in (
        (FIN.grossCents, 260000), (FIN.feeCents, 7600), (FIN.refundCents, 5000),
        (FIN.adjustmentCents, -400), (FIN.netCents, 247000),
    ):
        assert one(proof, predicate) == Literal(cents)

    purchases = set(graph.objects(proof, FIN.purchase))
    assert len(purchases) == 2
    assert {one(p, FIN.purchaseId) for p in purchases} == {Literal("purchase-A"), Literal("purchase-B")}
    assert len({deposit, proof, *purchases}) == 4
    assert all(isinstance(node, URIRef) for node in (deposit, proof, *purchases))
    for purchase in purchases:
        assert (purchase, RDF.type, FIN.CreditPurchase) in graph
        assert (purchase, None, deposit) not in graph
        assert (deposit, None, purchase) not in graph
    assert DESTINATION not in graph.serialize(format="nt")

    rebuilt = Graph()
    project(store=CustomerValidationStore(store.path), graph=rebuilt, payout_id=payout_id, **scope)
    assert set(rebuilt) == set(graph)
    assert snapshot(store) == before
    provider.payout_transactions.assert_called_once()
