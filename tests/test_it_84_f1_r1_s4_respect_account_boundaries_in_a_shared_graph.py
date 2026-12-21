"""IT-84F1R1S4. Account B's RDF must not alter account A's financial view."""
import json

from rdflib import Graph, Literal, RDF, URIRef

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CreditRepository, CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN, snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def test_respect_account_boundaries_in_a_shared_graph(billing_client, tmp_path, monkeypatch):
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

    def inspect():
        return validation_credits.inspect_credit_provenance(
            store=store, graph=expected, customer_account_id=ACCOUNT_ID, user_id=USER_ID,
        )

    baseline = inspect()
    assert baseline["freshness"] == "current"
    assert baseline["discrepancies"] == []

    def reconcile():
        return validation_credits.reconcile_credit_provenance(
            store=store, graph=expected, customer_account_id=ACCOUNT_ID,
        )

    clean = reconcile()
    assert clean["ledger_available"] == clean["rdf_available"] == 499
    assert clean["discrepancies"] == []
    assert {row["event_id"] for row in baseline["events"]} == {event_id, debit_id}

    # Build a separate account, origin and debit. No relationship points to A.
    other = URIRef("urn:private-b:account")
    grant = URIRef("urn:private-b:grant")
    use = URIRef("urn:private-b:debit")
    expected.add((other, FIN.accountId, Literal("private-b-account")))
    expected.add((grant, RDF.type, FIN.ComplimentaryGrant))
    expected.add((grant, FIN.account, other))
    expected.add((grant, FIN.ledgerEventId, Literal(debit_id + 1000)))
    expected.add((grant, FIN.creditQuantity, Literal(7)))
    expected.add((grant, FIN.lotId, Literal("private-b-lot")))
    expected.add((use, RDF.type, FIN.CreditChange))
    expected.add((use, FIN.account, other))
    expected.add((use, FIN.creditOrigin, grant))
    expected.add((use, FIN.changeKind, Literal("validation_credit_consumed")))
    expected.add((use, FIN.operationId, Literal("private-b-cycle")))
    expected.add((use, FIN.creditQuantity, Literal(1)))
    expected.add((use, FIN.availableDelta, Literal(-1)))

    # Even a bad ID in B's derived evidence must not create a duplicate in A.
    for other_id in (debit_id + 1001, debit_id):
        expected.set((use, FIN.ledgerEventId, Literal(other_id)))
        before_graph = set(expected)
        report = reconcile()
        view = inspect()
        assert set(expected) == before_graph
        assert snapshot(store) == committed
        assert "private-b" not in json.dumps([report, view])
        assert report == clean, f"Account B event ID {other_id} changed account A reconciliation"
        assert view["freshness"] == "current"
        assert view["discrepancies"] == []
        assert view["events"] == baseline["events"]
        assert view["ledger_available"] == view["rdf_available"] == 499
