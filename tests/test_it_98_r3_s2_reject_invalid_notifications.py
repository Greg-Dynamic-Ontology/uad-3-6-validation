"""IT-98R3S2. Invalid Stripe deliveries must leave the unpaid order untouched."""
import hmac
import json
import socket
import time

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
@pytest.mark.parametrize("defect", [
    "missing-signature", "sandbox-signature", "modified-body", "stale-timestamp",
])
def test_reject_invalid_notifications(sandbox, billing_client, monkeypatch, defect):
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
        headers={"Idempotency-Key": "it98-r3-s2-order"},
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
    raw = json.dumps({
        "id": "evt_IT98InvalidRetry", "object": "event", "type": "checkout.session.completed",
        "created": timestamp, "livemode": True, "account": merchant, "data": {"object": session},
    }).encode()

    def deliver(problem=None):
        headers = {"Content-Type": "application/json"}
        if problem != "missing-signature":
            stamp = str(timestamp - 3600 if problem == "stale-timestamp" else timestamp)
            secret = b"whsec_IT98test" if problem == "sandbox-signature" else b"whsec_IT98live"
            digest = hmac.digest(secret, stamp.encode() + b"." + raw, "sha256").hex()
            headers["Stripe-Signature"] = f"t={stamp},v1={digest}"
        # Keep the JSON semantically identical while changing the signed bytes.
        body = raw + b" " if problem == "modified-body" else raw
        return billing_client.post("https://testserver/payment-notifications", content=body, headers=headers)

    def snapshot():
        with CustomerValidationStore().connection() as db:
            return tuple(db.iterdump())

    before = snapshot()
    rejected = deliver(defect)
    assert rejected.status_code in (400, 401, 403)
    assert snapshot() == before
    assert _read_purchase(purchase_id) == pending
    assert _credits() == ([], [])

    # A rejected delivery must not consume the event ID or block a genuine retry.
    assert deliver().is_success
    assert _read_purchase(purchase_id)["status"] == "paid"
    lots, history = _credits()
    assert len(lots) == len(history) == 1
    assert lots[0][1:] == (ACCOUNT_ID, session["payment_intent"], quote["quantity"])
