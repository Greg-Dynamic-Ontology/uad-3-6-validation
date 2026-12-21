"""IT-84F4R1S3. Resume the same interrupted correction after restart."""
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


def test_resume_an_interrupted_correction_after_restart(billing_client, tmp_path, monkeypatch):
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

    with store.connection() as db:
        db.execute("INSERT INTO account_validation_cycles VALUES (?, ?, ?)",
                   ("cycle-replay-84", ACCOUNT_ID, "pending"))
        db.execute("INSERT INTO cv_cycles VALUES (?, ?)", ("cycle-replay-84", "{}"))
        db.execute("""INSERT INTO cv_validation_entitlements
            (entitlement_id, account_id, initial_cycle_id, credit_lot_id, policy_id,
             initial_validation_limit, resubmission_limit, authorized_at)
            VALUES (?, ?, ?, ?, 'IT-87', 1, 10, ?)""",
            ("entitlement-84", ACCOUNT_ID, "cycle-replay-84", issued["lot_id"], issued["effective_at"]))

    def entitlements():
        with store.connection() as db:
            return list(map(tuple, db.execute("SELECT * FROM cv_validation_entitlements")))

    original_entitlements = entitlements()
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

    graph = expected
    wrong = URIRef("urn:it84f4:disputed-origin")
    graph.set((debit, FIN.creditOrigin, wrong))

    def reconcile():
        return validation_credits.reconcile_credit_provenance(
            store=store, graph=graph, customer_account_id=ACCOUNT_ID,
        )

    finding, = reconcile()["discrepancies"]
    assert finding["kind"] == "conflicting" and finding["event_id"] == debit_id
    add = graph.add
    interrupted = []

    def fail_completion(triple):
        if triple[1:] == (RDF.type, FIN.ProvenanceCorrection):
            assert set(graph.objects(debit, FIN.creditOrigin)) == {issuance}
            interrupted.append(triple[0])
            raise ConnectionError("Final audit write interrupted")
        return add(triple)

    with monkeypatch.context() as patch:
        patch.setattr(graph, "add", fail_completion)
        with pytest.raises(ConnectionError, match="Final audit write interrupted"):
            validation_credits.correct_credit_provenance(
                store=store, graph=graph, customer_account_id=ACCOUNT_ID, operator_id="operator-84",
                authorize=lambda actor, account: actor == "operator-84" and account == ACCOUNT_ID,
                discrepancy=finding, predicate=FIN.creditOrigin,
            )
    assert interrupted

    # Simulate restart using only persisted triples and a reopened SQLite store.
    path = tmp_path / "interrupted.ttl"
    graph.serialize(destination=path, format="turtle")
    graph = Graph().parse(path, format="turtle")
    store = CustomerValidationStore(store.path)
    assert not set(graph.subjects(RDF.type, FIN.ProvenanceCorrection))
    audit, = graph.subjects(FIN.correctedEvent, debit)
    timestamp, = graph.objects(audit, FIN.correctedAt)
    assert set(graph.objects(debit, FIN.creditOrigin)) == {issuance}
    pending, = reconcile()["discrepancies"]
    assert pending["kind"] == "incomplete_correction" and pending["event_id"] == debit_id

    # A different authorized operator must preserve the original attribution.
    resumed = validation_credits.correct_credit_provenance(
        store=store, graph=graph, customer_account_id=ACCOUNT_ID, operator_id="recovery-84",
        authorize=lambda actor, account: actor == "recovery-84" and account == ACCOUNT_ID,
        discrepancy=pending, predicate=FIN.creditOrigin,
    )
    assert resumed == audit
    assert set(graph.subjects(RDF.type, FIN.ProvenanceCorrection)) == {audit}
    assert set(graph.subjects(FIN.correctedEvent, debit)) == {audit}
    assert set(graph.objects(debit, FIN.creditOrigin)) == {issuance}
    for field, value in (
        (FIN.correctedEvent, debit),
        (FIN.operatorId, Literal("operator-84")),
        (FIN.correctedAt, timestamp),
        (FIN.discrepancyKind, Literal("incorrect")),
        (FIN.correctedPredicate, FIN.creditOrigin),
        (FIN.previousValue, wrong),
        (FIN.correctedValue, issuance),
    ):
        assert set(graph.objects(audit, field)) == {value}
    assert reconcile()["discrepancies"] == []
    assert snapshot(store) == committed
    assert entitlements() == original_entitlements
    assert CycleStore(store).available_credits(ACCOUNT_ID) == 499
    assert provider.verified == [event]
