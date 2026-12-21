"""IT-84R2S2. SQLite commits survive an unavailable RDF destination.

Proposed internal sync result separates the financial commit from RDF status.
The synthetic graph rejects writes until recovery. No live outage is required.
"""
import json

from rdflib import Graph

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


class OutageGraph(Graph):
    available = False
    attempts = 0

    def add(self, triple):
        self.attempts += 1
        if not self.available:
            raise ConnectionError("IT-84R2S2: simulated GraphDB outage")
        return super().add(triple)


def test_handle_graphdb_unavailability(billing_client, tmp_path, monkeypatch):
    graph = OutageGraph()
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

    # A separate SQLite connection must see the full commit before publication.
    reopened = CustomerValidationStore(store.path)
    committed = snapshot(reopened)
    (event_id, document), = committed["cv_credit_history"]
    issued = json.loads(document)
    assert issued["kind"] == "purchased_credits_issued"
    assert issued["purchase_id"] == order["purchase_id"]
    assert issued["quantity"] == quote["quantity"] == 500
    assert len(committed["payment_credit_issuances"]) == 1
    assert CycleStore(reopened).available_credits(ACCOUNT_ID) == 500

    result = validation_credits.sync_credit_provenance(store=reopened, event_id=event_id, graph=graph)
    assert graph.attempts > 0 and len(graph) == 0
    assert result["event_id"] == event_id
    assert result["financial_committed"] is True
    assert result["provenance_status"] == "pending"
    assert snapshot(reopened) == committed

    # Retry only the provenance step from durable evidence, never the capture.
    graph.available = True
    recovered = CustomerValidationStore(store.path)
    result = validation_credits.sync_credit_provenance(store=recovered, event_id=event_id, graph=graph)
    expected = Graph()
    validation_credits.project_purchased_credit_issuance(store=recovered, event_id=event_id, graph=expected)
    assert len(expected) > 0 and set(graph) == set(expected)
    assert result["event_id"] == event_id
    assert result["financial_committed"] is True
    assert result["provenance_status"] == "synchronized"
    assert snapshot(recovered) == committed
    assert CycleStore(recovered).available_credits(ACCOUNT_ID) == 500
    assert provider.verified == [event]
