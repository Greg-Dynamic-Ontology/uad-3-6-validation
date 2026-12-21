"""IT-94R1S3. Account for financial exceptions without blocking later debits."""
import json

from rdflib import Graph, Literal, RDF

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CreditRepository, CycleStore, now
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN, snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def test_do_not_silently_omit_financial_exceptions(billing_client, tmp_path, monkeypatch):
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
        # A separate reversed payment has an outstanding refund overlap.
        validation_credits._record_overlap(
            db, dict(**account, payment_id="payment94", refund_id="refund94",
                     idempotency_key="request94", quantity=10, status="succeeded"),
            dict(dispute_id="dispute94", resolution_event_id="reversal94", status="reversed"),
            now().isoformat(),
        )
        CreditRepository(db).record(**account, kind="unknown_financial_event", quantity=7)
        repo = CreditRepository(db, validation_cycle_id="cycle-replay-84")
        validation_credits.consume_validation_credit(lot, USER_ID, repo, repo)

    committed = snapshot(store)
    (_, _), (review, review_doc), (unknown, unknown_doc), (debit, debit_doc) = committed["cv_credit_history"]
    assert json.loads(review_doc)["kind"] == "reconciliation_required"
    assert json.loads(unknown_doc)["kind"] == "unknown_financial_event"
    assert json.loads(debit_doc)["event_type"] == "validation_credit_consumed"
    assert CycleStore(store).available_credits(ACCOUNT_ID) == 499

    graph = Graph()
    progress = validation_credits.recover_credit_provenance(
        store=store, graph=graph, **account, operator_id="operator94",
        authorize=lambda actor, owner: actor == "operator94" and owner == ACCOUNT_ID,
    )
    report = validation_credits.reconcile_credit_provenance(store=store, graph=graph, **account)
    assert snapshot(store) == committed
    assert CycleStore(store).available_credits(ACCOUNT_ID) == report["ledger_available"] == 499
    change, = graph.subjects(FIN.ledgerEventId, Literal(debit))
    assert (change, RDF.type, FIN.CreditChange) in graph
    assert (change, FIN.availableDelta, Literal(-1)) in graph
    assert progress["synchronized"] == 2
    assert progress["total"] == 4 and progress["pending"] == 2, progress
    unresolved = {item["event_id"]: item for item in progress["unresolved"]}
    assert unresolved[unknown]["kind"] == "unsupported"
    assert dict(kind="reconciliation_required", payment_id="payment94", refund_id="refund94",
                dispute_id="dispute94", resolution_event_id="reversal94").items() <= unresolved[review].items()
    issues = {(item.get("event_id"), item["kind"]) for item in report["discrepancies"]}
    assert {(review, "reconciliation_required"), (unknown, "unsupported")} <= issues
