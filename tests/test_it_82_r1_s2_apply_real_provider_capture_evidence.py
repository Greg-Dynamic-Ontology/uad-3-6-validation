"""IT-82R1S2. Offline signed Stripe sandbox events against the configured adapter."""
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
    ACCOUNT_ID, SESSION, billing_client, sandbox,
)


def test_apply_real_provider_capture_evidence(sandbox, billing_client, monkeypatch):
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
                                   headers={"Idempotency-Key": "it82-capture-order"})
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
        "payment_intent": "pi_IT82Capture", "amount_total": quote["price_cents"],
        "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }

    def deliver(event_id, *, tamper=False, age=0):
        timestamp = int(time.time()) - age
        raw = json.dumps({
            "id": event_id, "object": "event", "type": "checkout.session.completed",
            "created": timestamp, "livemode": False, "data": {"object": session},
        }).encode()
        digest = hmac.new(b"whsec_IT82Synthetic", str(timestamp).encode() + b"." + raw,
                          hashlib.sha256).hexdigest()
        return billing_client.post("/payment-notifications",
                                   content=raw + b" " if tamper else raw,
                                   headers={"Content-Type": "application/json",
                                            "Stripe-Signature": f"t={timestamp},v1={digest}"})

    for invalid in ({"tamper": True}, {"age": 3600}):
        rejected = deliver("evt_IT82Invalid", **invalid)
        assert rejected.status_code in (400, 401, 403)
        assert _read_purchase(purchase_id) == pending and _credits() == ([], [])

    original = None
    for event_id in ("evt_IT82Capture", "evt_IT82Capture", "evt_IT82Redelivery"):
        response = deliver(event_id)
        assert response.is_success, (
            f"IT-82R1S2: valid signed Stripe sandbox capture rejected with HTTP {response.status_code}"
        )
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
