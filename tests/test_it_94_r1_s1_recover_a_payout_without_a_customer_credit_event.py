"""IT-94R1S1. Recover a merchant payout without a customer credit event."""
import json
from unittest.mock import Mock

import pytest
from rdflib import Graph, Literal, RDF

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import merchant_payouts, validation_credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, USER_ID, MERCHANT_ACCOUNT_ID, billing_client,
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
def test_recover_a_payout_without_a_customer_credit_event(billing_client, sandbox, tmp_path):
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
        other = "it94-other"
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   ("user94", "identity94", "Second admin", "12025550124", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (other, "Second account", 1))
        db.execute("INSERT INTO entry_memberships SELECT ?, ?, role, active FROM entry_memberships "
                   "WHERE customer_account_id=? AND user_account_id=?", (other, "user94", ACCOUNT_ID, USER_ID))
        for suffix, gross, fee in (("A", 50000, 1500), ("B", 210000, 6100)):
            owner = ACCOUNT_ID if suffix == 'A' else other
            add("charge", "ch_" + suffix, gross, fee)
            payment = "pi_" + suffix
            settlement = dict(payment_id=payment, charge_id="ch_" + suffix,
                              balance_transaction_id=rows[-1]["id"], currency="USD",
                              gross_cents=gross, fee_cents=fee, net_cents=gross-fee)
            purchase = dict(purchase_id="purchase-" + suffix, customer_account_id=owner,
                            merchant_environment="sandbox", merchant_account_id=MERCHANT_ACCOUNT_ID,
                            payment_id=payment, status="paid", merchant_settlement=settlement)
            db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                       (purchase["purchase_id"], owner, json.dumps(purchase)))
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

    assert not before["cv_credit_history"]
    calls = list(sandbox)
    graph = Graph()

    def check_access():
        for user, own, foreign, hidden in (
            (USER_ID, ACCOUNT_ID, other, "purchase-B"),
            ("user94", other, ACCOUNT_ID, "purchase-A"),
        ):
            view = validation_credits.inspect_credit_provenance(
                store=store, graph=graph, customer_account_id=own, user_id=user)
            assert hidden not in repr(view) and foreign not in repr(view)
            with pytest.raises(PermissionError):
                validation_credits.inspect_credit_provenance(
                    store=store, graph=graph, customer_account_id=foreign, user_id=user)

    check_access()
    recover = getattr(merchant_payouts, "recover_payout_provenance", None)
    assert callable(recover), "IT-94R1S1: missing merchant-scoped payout discovery and recovery"

    def authorized(actor, environment, merchant):
        return (actor, environment, merchant) == ("operator94", "sandbox", MERCHANT_ACCOUNT_ID)

    for attempt in range(2):
        recover(store=CustomerValidationStore(store.path), graph=graph, **scope,
                operator_id="operator94", authorize=authorized)
        deposit, = graph.subjects(RDF.type, FIN.MerchantPayout)
        assert graph.value(deposit, FIN.payoutId, any=False) == Literal(payout_id)
        assert graph.value(deposit, FIN.amountCents, any=False) == Literal(evidence["payout_cents"])
        proof, = graph.objects(deposit, FIN.reconciliation)
        purchases = list(graph.objects(proof, FIN.purchase))
        assert len(purchases) == 2
        assert {graph.value(p, FIN.purchaseId, any=False) for p in purchases} == {
            Literal(key) for key in evidence["purchase_ids"]}
        for predicate, key in (
            (FIN.grossCents, "gross_cents"), (FIN.feeCents, "fee_cents"),
            (FIN.refundCents, "refund_cents"), (FIN.adjustmentCents, "adjustment_cents"),
            (FIN.netCents, "net_cents"),
        ):
            assert graph.value(proof, predicate, any=False) == Literal(evidence[key])
        if attempt == 0:
            first = set(graph)
        else:
            assert set(graph) == first
        check_access()
        assert snapshot(store) == before
        provider.payout_transactions.assert_called_once()
        assert list(sandbox) == calls
