"""IT-95R2S1. Proposed POST /credit-refunds with account-scoped Idempotency-Key."""
from contextlib import closing
import hashlib
import hmac
import json
import socket
import time

import sqlite3
from urllib.parse import parse_qs

import httpx

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore, account_credit_balance
from app.services.validation_credits import read_refund
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, MERCHANT_ACCOUNT_ID, SESSION, TEST_KEY, USER_ID, billing_client, sandbox,
)


def test_use_the_configured_adapter_for_an_authorized_refund(sandbox, billing_client, monkeypatch):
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

    assert entry._checkout_provider is None
    capture = deliver("evt_IT95Paid")
    assert capture.is_success, capture.text
    (lot,), (issuance,) = _credits()
    lot_id, owner, payment, remaining = lot
    assert (owner, payment, remaining) == (ACCOUNT_ID, session["payment_intent"], 500)
    assert _read_purchase(purchase_id)["status"] == "paid"
    path = CustomerValidationStore().path
    key = "it95-refund-ten"
    body = dict(**account, purchase_id=purchase_id, lot_id=lot_id, quantity=10)
    headers = {"Idempotency-Key": key, "Origin": str(billing_client.base_url).rstrip("/")}
    amount = quote["price_cents"] * 10 // quote["quantity"]
    assert amount == 4200

    def committed_hold():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            hold = read_refund(db, ACCOUNT_ID, key)
            assert hold and hold["status"] == "held"
            assert dict(**body, actor_id=USER_ID, payment_id=payment, amount_cents=amount,
                        currency="USD", merchant_environment="sandbox",
                        merchant_account_id=MERCHANT_ACCOUNT_ID).items() <= hold.items()
            assert account_credit_balance(db, ACCOUNT_ID).available == 490
            assert db.execute("SELECT count(*) FROM credit_refunds").fetchone()[0] == 1
            return hold

    original = httpx.HTTPTransport.handle_request
    dispatches = []
    sandbox.clear()

    def transport(client, request):
        if request.method == "GET":
            return original(client, request)
        assert request.method == "POST" and str(request.url) == "https://api.stripe.com/v1/refunds"
        assert request.headers["authorization"] == "Bearer " + TEST_KEY
        assert any(kind == "account" for kind, _, _ in sandbox)
        hold = committed_hold()
        assert not hold.get("refund_id")
        fields = parse_qs(request.read().decode(), strict_parsing=True)
        assert fields["payment_intent"] == [payment]
        assert fields["amount"] == [str(amount)]
        provider_key = request.headers["idempotency-key"]
        assert provider_key.strip() and provider_key != key
        dispatches.append(provider_key)
        return httpx.Response(200, json=dict(
            object="refund", id="re_IT95Ten", payment_intent=payment, amount=amount,
            currency="usd", livemode=False, status="pending",
            metadata={k[9:-1]: v[0] for k, v in fields.items() if k.startswith("metadata[")},
        ))

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)
    for _ in range(2):
        response = billing_client.post("/credit-refunds", json=body, headers=headers)
        assert response.is_success, f"Configured refund request failed: {response.status_code} {response.text}"
        assert len(dispatches) == 1
        assert committed_hold()["refund_id"] == "re_IT95Ten"
        lots, history = _credits()
        assert lots == [(lot_id, ACCOUNT_ID, payment, 490)]
        assert len(history) == 2 and history[0] == issuance
        event = json.loads(history[1][1])
        assert event["kind"] == "refund_credits_held" and event["idempotency_key"] == key
