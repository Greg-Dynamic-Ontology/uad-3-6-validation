"""Offline rollback with a committed payment and unpublished SQLite event."""
import hmac
import json
import socket
import time
from copy import deepcopy

import pytest
from rdflib import Literal, Namespace, RDF

from app import railway_routing
from app.services.account_cycle_validation import CycleStore
from app.services.validation_credits import recover_credit_publications
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)
from tests.test_it_98_r6_s1_recover_a_missed_notification_with_graphdb_unavailable import (
    RecoveringDestination,
)


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
def test_roll_back_an_unhealthy_deployment_without_erasing_transactions(
    sandbox, billing_client, monkeypatch,
):
    def offline(*args, **kwargs):
        pytest.fail("External connection attempted during simulated capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, calls = sandbox
    ledger = CycleStore()
    ledger.initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "rollback-order"},
    )
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["merchant_environment"] == mode == "production"
    assert pending["merchant_account_id"] == merchant
    assert pending["status"] == "pending" and _credits() == ([], [])
    (form, _), = [call for call in calls if call != "account"]
    session = {
        "object": "checkout.session", "id": pending["checkout_id"], "mode": "payment",
        "client_reference_id": form["client_reference_id"][0], "livemode": True,
        "status": "complete", "payment_status": "paid", "payment_intent": "pi_Rollback",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }
    before = ledger.available_credits(ACCOUNT_ID)
    timestamp = int(time.time())

    def notify(event_id="evt_Rollback", *, older=False):
        event = {
            "id": event_id, "object": "event", "type": "checkout.session.completed",
            "created": timestamp - 60 if older else timestamp, "livemode": True,
            "account": merchant, "data": {"object": {**session, "payment_status": "unpaid" if older else "paid"}},
        }
        raw = json.dumps(event).encode()
        stamp = str(int(time.time()))
        digest = hmac.digest(b"whsec_IT98live", stamp.encode() + b"." + raw, "sha256").hex()
        return billing_client.post(
            "https://testserver/payment-notifications", content=raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": f"t={stamp},v1={digest}"},
        )

    assert notify().is_success
    paid = _read_purchase(purchase_id)
    committed = _credits()
    lots, history = committed
    assert paid["status"] == "paid" and len(lots) == len(history) == 1
    destination = RecoveringDestination()

    def publish():
        return recover_credit_publications(
            store=ledger.store, destination=destination, customer_account_id=ACCOUNT_ID,
            operator_id="publisher", authorize=lambda actor, owner: (
                actor == "publisher" and owner == ACCOUNT_ID
            ),
        )

    assert publish()["pending"] == 1
    destination.available = True
    services = {
        "production": dict(artifact="unhealthy", previous="stable", healthy=False,
                           sqlite_path=ledger.store.path, notifications=["evt_Retry"]),
        "qa": dict(artifact="qa-build", healthy=True, notifications=["qa-only"]),
    }
    original = deepcopy(services)
    steps, records = [], []

    def stop_sales(target):
        assert target == "production"
        steps.append("stopped")

    def compatible(*, artifact, sqlite_path):
        assert artifact == "stable" and sqlite_path == ledger.store.path
        steps.append("compatible")
        return True

    def deploy(*, target, artifact):
        assert target == "production" and artifact == "stable"
        assert "stopped" in steps and "compatible" in steps
        services[target]["artifact"] = artifact
        steps.append("deployed")

    def recover(*, target, sqlite_path):
        assert target == "production" and sqlite_path == ledger.store.path
        assert steps[-1] == "deployed"
        assert _read_purchase(purchase_id) == paid and _credits() == committed
        assert services[target]["notifications"] == ["evt_Retry"]
        assert notify(services[target]["notifications"].pop()).is_success
        assert publish()["synchronized"] == 1
        steps.append("recovered")

    def verify(target):
        assert target == "production" and steps[-1] == "recovered"
        assert _credits() == committed and _read_purchase(purchase_id) == paid
        assert ledger.available_credits(ACCOUNT_ID) == before + quote["quantity"]
        fin = Namespace("https://dynamicontology.com/uad36/financial#")
        grant, = destination.graph.subjects(RDF.type, fin.PurchasedCreditIssuance)
        assert destination.graph.value(grant, fin.ledgerEventId) == Literal(history[0][0])
        assert destination.graph.value(grant, fin.lotId) == Literal(lots[0][0])
        steps.append("verified")
        return True

    rollback = getattr(railway_routing, "rollback_unhealthy_build", None)
    assert callable(rollback), "Missing transaction-preserving Railway rollback"
    rollback(actor="release-operator", authorized=True, target="production",
             services=services, stop_sales=stop_sales, compatible=compatible,
             deploy=deploy, recover=recover, verify=verify, audit=records.append)

    assert steps[-1] == "verified" and steps.count("deployed") == 1
    assert services["production"]["artifact"] == "stable"
    assert services["qa"] == original["qa"]
    assert publish()["total"] == 0 and destination.writes == 1
    assert _credits() == committed and _read_purchase(purchase_id) == paid
    assert any(record["actor"] == "release-operator" and record["target"] == "production"
               and record["previous_version"] == "unhealthy" and record["build"] == "stable"
               and record["verified"] is True for record in records)
