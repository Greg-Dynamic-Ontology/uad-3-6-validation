"""Exercise both mounted Stripe listeners with synthetic checkout and signed bytes."""
import hmac
import json
import sqlite3
import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from app.railway_routing import create_router
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import ACCOUNT_ID, billing_client, sandbox as stripe_fixture


@pytest.fixture
def sandbox(stripe_fixture, monkeypatch):
    secret = "whsec_synthetic_" + stripe_fixture[0]
    monkeypatch.setenv("UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET", secret)
    return (*stripe_fixture, secret.encode())


@pytest.mark.parametrize("stripe_fixture", ["production", "sandbox"], indirect=True, ids=["production", "qa"])
def test_deliver_signed_events_directly_to_the_intended_listener(sandbox, billing_client, tmp_path, monkeypatch):
    mode, merchant, _, calls, secret = sandbox
    live = mode == "production"
    base = "/uad" if live else "/uad-qa"
    endpoint = "https://dynamicontology.com" + base + "/payment-notifications"
    cycles = CycleStore()
    cycles.initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id},
                                   headers={"Idempotency-Key": "listener-order"})
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["status"] == "pending" and _credits() == ([], [])
    assert (pending["merchant_environment"], pending["merchant_account_id"]) == (mode, merchant)
    peer = tmp_path / "peer.sqlite3"
    with cycles.store.connection() as source, closing(sqlite3.connect(peer)) as copy:
        source.backup(copy)
        before = list(copy.iterdump())

    (form, _), = [call for call in calls if call != "account"]
    session = dict(object="checkout.session", id=pending["checkout_id"], mode="payment",
                   client_reference_id=purchase_id, livemode=live, status="complete",
                   payment_status="paid", payment_intent="pi_listener", amount_total=quote["price_cents"],
                   currency=quote["currency"].lower(),
                   metadata={k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")})
    stamp = int(time.time())
    event = dict(id="evt_listener", object="event", type="checkout.session.completed",
                 created=stamp, livemode=live, account=merchant, data={"object": session})
    raw = json.dumps(event, indent=2).encode() + b"\n"
    digest = hmac.digest(secret, str(stamp).encode() + b"." + raw, "sha256").hex()
    signature = f"t={stamp},v1={digest}"
    deliveries = []

    def listener(root):
        async def receive_event(scope, receive, send):
            body = bytearray()

            async def observe():
                message = await receive()
                body.extend(message.get("body", b""))
                return message

            with monkeypatch.context() as settings:
                settings.setenv("UAD_CUSTOMER_STORE", str(cycles.store.path if root == base else peer))
                await billing_client.app(scope, observe, send)
            deliveries.append((root, bytes(body), dict(scope["headers"])[b"stripe-signature"].decode()))
        return receive_event

    gateway = create_router(production=listener("/uad"), qa=listener("/uad-qa"),
                            website=PlainTextResponse("Wrong service", status_code=421))
    client = TestClient(gateway, follow_redirects=False)
    client.app_state.update(billing_client.app_state)
    response = client.post(endpoint, content=raw, headers={"Content-Type": "application/json",
                                                           "Stripe-Signature": signature})
    assert deliveries == [(base, raw, signature)]
    assert response.is_success and not response.history and "location" not in response.headers
    paid = _read_purchase(purchase_id)
    assert paid["status"] == "paid" and paid["payment_id"] == session["payment_intent"]
    lots, history = _credits()
    assert len(lots) == len(history) == 1
    assert tuple(lots[0][1:]) == (ACCOUNT_ID, paid["payment_id"], quote["quantity"])
    assert json.loads(history[0][1])["purchase_id"] == purchase_id
    with closing(sqlite3.connect(peer)) as copy:
        assert list(copy.iterdump()) == before