"""IT-95R2S2. Recover a lost refund response by merchant, payment and request."""
import os
from contextlib import closing
import hashlib
import hmac
import json

import time

import sqlite3
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from app.services.customer_accounts import CustomerAccountRole

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore, account_credit_balance
from app.services.validation_credits import read_refund
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, MERCHANT_ACCOUNT_ID, SESSION, TEST_KEY, USER_ID, IDENTITY_ID, sandbox,
)


@pytest.mark.parametrize("outcome,state,balance", [
    ("succeeded", "completed", 490),
    ("failed", "failed", 500),
    ("unavailable", "held", 490),
    ("ambiguous", "held", 490),
])
def test_reconcile_a_refund_without_a_saved_provider_refund_id(
    sandbox, tmp_path, monkeypatch, outcome, state, balance,
):
    from app import main

    path = tmp_path / "customer-validation.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": IDENTITY_ID})
    assert entry._checkout_provider is None
    store = CustomerValidationStore()
    CycleStore(store).initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, 1)",
                   (USER_ID, IDENTITY_ID, "Test administrator", "12025550123"))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)", (ACCOUNT_ID, "Test account"))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value))

    settings = {k: v for k, v in os.environ.items() if k.startswith(("WORKOS_", "UAD_PAYMENT_"))}

    def start():
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        return TestClient(main.app)

    with start() as billing_client:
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


        original = httpx.HTTPTransport.handle_request
        writes, lookups = [], []
        remote = {}

        def transport(client, request):
            assert request.url.host == "api.stripe.com" and request.url.scheme == "https"
            assert request.headers["authorization"] == "Bearer " + TEST_KEY
            if request.url.path == "/v1/account":
                return original(client, request)
            assert request.url.path == "/v1/refunds"
            if request.method == "POST":
                writes.append(request.headers["idempotency-key"])
                fields = parse_qs(request.read().decode())
                assert fields["payment_intent"] == [payment] and fields["amount"] == [str(amount)]
                remote.update(object="refund", id="re_IT95Lost", payment_intent=payment,
                              amount=amount, currency="usd", livemode=False,
                              metadata={k[9:-1]: v[0] for k, v in fields.items() if k.startswith("metadata[")})
                raise httpx.ReadTimeout("Lost refund response", request=request)
            assert request.method == "GET" and request.url.params["payment_intent"] == payment
            lookups.append(payment)
            if outcome == "unavailable":
                raise httpx.ReadTimeout("Lookup unavailable", request=request)
            match = dict(remote, status="succeeded")
            if outcome == "failed":
                match.update(status="failed", failure_reason="declined", refunded_cents=0)
            # Another refund of the same amount on this payment belongs to a different request.
            data = [dict(remote, id="re_Other", status="succeeded", metadata={}), match]
            if outcome == "ambiguous":
                data.append(dict(match, id="re_SecondMatch"))
            return httpx.Response(200, json=dict(object="list", data=data, has_more=False))

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)
        response = billing_client.post("/credit-refunds", json=body, headers=headers)
        assert response.status_code == 503 and len(writes) == 1

    def inspect():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            return read_refund(db, ACCOUNT_ID, key), account_credit_balance(db, ACCOUNT_ID).available

    hold, available = inspect()
    assert hold["status"] == "held" and not hold.get("refund_id") and available == 490
    assert hold["merchant_account_id"] == MERCHANT_ACCOUNT_ID and hold["actor_id"] == USER_ID
    assert remote["metadata"]["uad_refund_key"] == writes[0]
    for attempt in range(2):
        sandbox.clear()
        with start() as restarted:
            assert restarted.app.state._configured_checkout is not None
            response = restarted.post(f"/credit-refunds/{key}/reconcile", json=account,
                                      headers={"Origin": str(restarted.base_url).rstrip("/")})
        if not attempt or state == "held":
            assert len(lookups) == attempt + 1, "Configured adapter did not look up the original refund"
            assert any(kind == "account" for kind, _, _ in sandbox)
        assert len(writes) == 1
        refund, available = inspect()
        assert (refund["status"], available) == (state, balance)
        if state == "held":
            assert response.json()["status"] == "unresolved" and refund == hold
        else:
            assert response.is_success and response.json()["status"] == state
            assert refund["refund_id"] == remote["id"]
        lots, history = _credits()
        kinds = [json.loads(doc)["kind"] for _, doc in history]
        assert kinds.count("refund_credits_held") == 1
        assert kinds.count("refund_completed") == int(state == "completed")
        assert kinds.count("refund_failed") == kinds.count("refund_hold_released") == int(state == "failed")
        if attempt == 0:
            first = refund, lots, history
        else:
            assert (refund, lots, history) == first
