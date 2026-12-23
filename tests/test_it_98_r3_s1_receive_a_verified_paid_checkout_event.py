"""IT-98R3S1. Production-mode checkout and signed delivery over in-process HTTPS."""
import hmac
import json
import socket
import time

import pytest

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
def test_receive_a_verified_paid_checkout_event(sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("External connection attempted during simulated capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, calls = sandbox
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it98-r3-s1-order"},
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
        "status": "complete", "payment_status": "paid", "payment_intent": "pi_IT98Capture",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }
    timestamp = int(time.time())

    def deliver(event_id, *, age=0, tamper=False):
        event = {
            "id": event_id, "object": "event", "type": "checkout.session.completed",
            "created": timestamp, "livemode": True, "account": merchant, "data": {"object": session},
        }
        raw = json.dumps(event, indent=2).encode()
        stamp = str(timestamp - age)
        digest = hmac.digest(b"whsec_IT98live", stamp.encode() + b"." + raw, "sha256").hex()
        return billing_client.post(
            "https://testserver/payment-notifications", content=raw + b" " if tamper else raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": f"t={stamp},v1={digest}"},
        )

    for invalid in ({"tamper": True}, {"age": 3600}):
        assert deliver("evt_IT98Capture", **invalid).status_code in (400, 401, 403)
        assert _read_purchase(purchase_id) == pending and _credits() == ([], [])

    original = None
    for event_id in ("evt_IT98Capture", "evt_IT98Capture", "evt_IT98Redelivery"):
        response = deliver(event_id)
        assert response.is_success, f"Matching signed checkout returned HTTP {response.status_code}"
        # Independent SQLite reads must see the committed entitlement on acknowledgement.
        paid = _read_purchase(purchase_id)
        assert paid["status"] == "paid" and paid["payment_id"] == session["payment_intent"]
        assert paid["accepted_quote"] == quote
        lots, history = _credits()
        assert len(lots) == len(history) == 1
        lot_id, owner, payment, remaining = lots[0]
        assert (owner, payment, remaining) == (ACCOUNT_ID, session["payment_intent"], 500)
        issuance = json.loads(history[0][1])
        assert issuance["kind"] == "purchased_credits_issued"
        assert issuance["purchase_id"] == purchase_id and issuance["lot_id"] == lot_id
        assert issuance["payment_id"] == payment and issuance["quantity"] == quote["quantity"]
        if original is None:
            original = (paid, lots, history)
        assert (paid, lots, history) == original
