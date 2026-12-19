"""IT-82R3S1. Offline simulation of the sandbox readiness evidence contract.

Proposed purchase.readiness_evidence records only the exercised stages.
This test never contacts Stripe and cannot certify a live integration.
"""
import hashlib
import hmac
import json
import socket
import time

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, SESSION, TEST_KEY, billing_client, sandbox,
)


def test_report_test_environment_verification_honestly(sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        raise AssertionError("No external network access during sandbox capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={
        **account, "package_id": "uad-credits-500",
    })
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id},
                                   headers={"Idempotency-Key": "it82-readiness-order"})
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["checkout_id"] == SESSION and pending["status"] == "pending"
    assert _credits() == ([], [])
    form, = [data for kind, data, _ in sandbox if kind == "checkout"]
    session = {
        "object": "checkout.session", "id": SESSION, "mode": "payment",
        "client_reference_id": form["client_reference_id"][0],
        "livemode": False, "status": "complete", "payment_status": "paid",
        "payment_intent": "pi_IT82Readiness", "amount_total": quote["price_cents"],
        "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }

    def deliver(event_id):
        timestamp = int(time.time())
        raw = json.dumps({
            "id": event_id, "object": "event", "type": "checkout.session.completed",
            "created": timestamp, "livemode": False, "data": {"object": session},
        }).encode()
        digest = hmac.new(b"whsec_IT82Synthetic", str(timestamp).encode() + b"." + raw,
                          hashlib.sha256).hexdigest()
        return billing_client.post("/payment-notifications",
                                   content=raw,
                                   headers={"Content-Type": "application/json",
                                            "Stripe-Signature": f"t={timestamp},v1={digest}"})

    assert not pending.get("readiness_evidence"), "Checkout alone cannot prove capture"
    first = deliver("evt_IT82Readiness")
    assert first.is_success, first.status_code
    paid = _read_purchase(purchase_id)
    assert paid["status"] == "paid" and paid["payment_id"] == session["payment_intent"]
    lots, history = _credits()
    assert len(lots) == len(history) == 1
    assert lots[0][-1] == quote["quantity"] == 500

    evidence = paid.get("readiness_evidence")
    assert evidence, "IT-82R3S1: missing durable sandbox readiness evidence"
    assert evidence["provider"] == "stripe"
    assert evidence["environment"] == "sandbox"
    assert evidence["checkout_id"] == SESSION
    assert evidence["payment_id"] == paid["payment_id"]
    assert evidence["event_id"] == "evt_IT82Readiness"
    assert evidence["recorded_at"] == paid["confirmed_at"]
    assert sorted(evidence["exercised_behaviors"]) == [
        "credit_issuance", "hosted_checkout", "signed_capture_verification",
    ]
    assert evidence["production_capture_verified"] is False
    assert evidence["bank_receipt_verified"] is False
    assert not evidence.get("production_ready")
    for sensitive in (TEST_KEY, "whsec_IT82Synthetic", checkout.json()["checkout_url"]):
        assert sensitive not in json.dumps(evidence)

    replay = deliver("evt_IT82ReadinessRetry")
    assert replay.is_success, replay.status_code
    assert _read_purchase(purchase_id)["readiness_evidence"] == evidence
    assert _credits() == (lots, history)
