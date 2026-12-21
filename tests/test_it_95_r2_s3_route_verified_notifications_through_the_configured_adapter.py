"""IT-95R2S3. Duplicate signed refund and dispute notifications across restart."""
import os

import hashlib
import hmac
import json

import time


from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from app.services.customer_accounts import CustomerAccountRole

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore
from app.services.validation_credits import apply_verified_dispute
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, MERCHANT_ACCOUNT_ID, SESSION, TEST_KEY, USER_ID, IDENTITY_ID, sandbox,
)


@pytest.mark.parametrize("status,effect,balance", [
    ("succeeded", "refund_completed", 490),
    ("needs_response", "dispute_credits_held", 0),
    ("won", "dispute_credits_released", 500),
    ("lost", "dispute_credits_removed", 0),
])
def test_route_verified_notifications_through_the_configured_adapter(
    sandbox, tmp_path, monkeypatch, status, effect, balance,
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
        writes = []
        refund = {}

        def transport(client, request):
            if request.method == "GET":
                return original(client, request)
            writes.append(request.url.path)
            assert str(request.url) == "https://api.stripe.com/v1/refunds"
            assert request.headers["authorization"] == "Bearer " + TEST_KEY
            fields = parse_qs(request.read().decode())
            assert fields["payment_intent"] == [payment] and fields["amount"] == [str(amount)]
            refund.update(object="refund", id="re_IT95", payment_intent=payment,
                          amount=amount, currency="usd", livemode=False,
                          metadata={k[9:-1]: v[0] for k, v in fields.items() if k.startswith("metadata[")})
            return httpx.Response(200, json=dict(refund, status="pending"))

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)
        resolving = status in ("won", "lost")
        if status == "succeeded":
            response = billing_client.post("/credit-refunds", json=body, headers=headers)
            assert response.is_success and CycleStore(store).available_credits(ACCOUNT_ID) == 490
            kind = "refund.updated"
            obj = dict(refund, status=status)
        else:
            kind = "charge.dispute.closed" if resolving else "charge.dispute.created"
            obj = dict(object="dispute", id="dp_IT95", payment_intent=payment, charge="ch_IT95",
                       amount=quote["price_cents"], currency="usd", livemode=False, status=status)
            if resolving:
                # Establish the prerequisite independently of the opening notification handler.
                apply_verified_dispute(store, dict(
                    **account, merchant_environment="sandbox", merchant_account_id=MERCHANT_ACCOUNT_ID,
                    purchase_id=purchase_id, payment_id=payment, dispute_id=obj["id"],
                    currency="USD", amount_cents=obj["amount"], event_type="dispute.opened",
                    event_id="evt_IT95Open", status="open",
                ))
                assert CycleStore(store).available_credits(ACCOUNT_ID) == 0

        event_id = "evt_IT95_" + status
        timestamp = int(time.time())
        raw = json.dumps(dict(id=event_id, type=kind, object="event", account=MERCHANT_ACCOUNT_ID,
                              livemode=False, created=timestamp, data={"object": obj})).encode()
        digest = hmac.new(b"whsec_IT82Synthetic", str(timestamp).encode() + b"." + raw,
                          hashlib.sha256).hexdigest()

        def notify(client):
            response = client.post("/payment-notifications", content=raw, headers={
                "Content-Type": "application/json", "Stripe-Signature": f"t={timestamp},v1={digest}"})
            assert response.is_success, f"Configured adapter rejected {kind} ({status}): {response.status_code}"

        notify(billing_client)
        first = _credits()
        assert CycleStore(store).available_credits(ACCOUNT_ID) == balance

    with start() as restarted:
        assert entry._checkout_provider is None
        notify(restarted)
        assert _credits() == first
        assert CycleStore(CustomerValidationStore(path)).available_credits(ACCOUNT_ID) == balance
        events = [json.loads(doc) for _, doc in first[1]]
        change, = [event for event in events if event["kind"] == effect]
        assert change["resolution_event_id" if resolving else "provider_event_id"] == event_id
        assert change["refund_id" if status == "succeeded" else "dispute_id"] == obj["id"]
        assert dict(**account, merchant_environment="sandbox", merchant_account_id=MERCHANT_ACCOUNT_ID,
                    purchase_id=purchase_id, payment_id=payment, lot_id=lot_id,
                    issuance_event_id=issuance[0], quantity=10 if status == "succeeded" else 500
                    ).items() <= change.items()
        assert writes == (["/v1/refunds"] if status == "succeeded" else [])
