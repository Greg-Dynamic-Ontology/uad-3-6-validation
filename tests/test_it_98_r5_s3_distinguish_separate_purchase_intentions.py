"""IT-98R5S3. Separate orders for the same package must each earn one grant."""
import hmac
import json
import socket
import time

import httpx
import pytest

from app.adapters.stripe_checkout import _StripeCheckout
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r4_s1_match_the_live_catalog_to_the_server import (
    ACCOUNT_ID, PRICE_IDS, billing_client, sandbox as catalog,
)


@pytest.fixture
def sandbox(catalog, monkeypatch):
    sessions, _ = catalog
    transport = _StripeCheckout.transport
    by_key = {}

    def respond(request):
        if request.method != "POST" or request.url.path != "/v1/checkout/sessions":
            return transport.handle_request(request)
        key = request.headers["Idempotency-Key"]
        assert key.strip()
        if key not in by_key:
            response = transport.handle_request(request)
            assert response.status_code == 200
            session = response.json()
            session["id"] = f"cs_live_IT98Order{len(by_key) + 1}"
            session["url"] = "https://checkout.stripe.com/c/pay/" + session["id"]
            by_key[key] = session
        return httpx.Response(200, json=by_key[key])

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    return sessions, by_key


def test_distinguish_separate_purchase_intentions(sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection during simulated purchases")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    sessions, by_key = sandbox
    ledger = CycleStore()
    ledger.initialize()
    before = ledger.available_credits(ACCOUNT_ID)
    account = {"customer_account_id": ACCOUNT_ID}
    package = "uad-credits-500"
    orders = []
    for number in (1, 2):
        selected = billing_client.post("/credit-quotes", json={**account, "package_id": package})
        assert selected.status_code == 201
        quote_id = selected.json()["quote_id"]
        accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
        assert accepted.status_code == 200
        checkout = billing_client.post(
            "/credit-checkouts", json={**account, "quote_id": quote_id},
            headers={"Idempotency-Key": f"it98-independent-order-{number}"},
        )
        assert checkout.status_code == 201
        assert len(by_key) == number
        form, pending, _ = sessions[-1]
        assert pending["accepted_quote"] == accepted.json()
        assert form["line_items[0][price]"] == [PRICE_IDS[package]]
        assert form["client_reference_id"] == [checkout.json()["purchase_id"]]
        orders.append({
            **list(by_key.values())[-1], "status": "complete", "payment_status": "paid",
            "payment_intent": f"pi_IT98Order{number}",
            "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
        })

    assert orders[0]["client_reference_id"] != orders[1]["client_reference_id"]
    assert orders[0]["metadata"]["quote_id"] != orders[1]["metadata"]["quote_id"]
    assert orders[0]["id"] != orders[1]["id"]
    assert _credits() == ([], [])

    # Fulfill the second order first, then replay both signed events.
    for index, count in ((1, 1), (0, 2), (1, 2), (0, 2)):
        timestamp = int(time.time())
        raw = json.dumps({
            "id": f"evt_IT98Order{index + 1}", "object": "event", "created": timestamp,
            "type": "checkout.session.completed", "livemode": True, "account": "acct_IT98Catalog",
            "data": {"object": orders[index]},
        }).encode()
        digest = hmac.digest(b"whsec_IT98Catalog", str(timestamp).encode() + b"." + raw, "sha256").hex()
        response = billing_client.post("https://testserver/payment-notifications", content=raw, headers={
            "Content-Type": "application/json", "Stripe-Signature": f"t={timestamp},v1={digest}",
        })
        assert response.is_success
        assert ledger.available_credits(ACCOUNT_ID) == before + 500 * count
        lots, history = _credits()
        assert len(lots) == len(history) == count
        if count == 1:
            assert _read_purchase(orders[0]["client_reference_id"])["status"] == "pending"

    grants = [json.loads(document) for _, document in history]
    for order in orders:
        purchase_id = order["client_reference_id"]
        paid = _read_purchase(purchase_id)
        assert paid["status"] == "paid" and paid["payment_id"] == order["payment_intent"]
        grant, = [g for g in grants if g["purchase_id"] == purchase_id]
        assert grant["kind"] == "purchased_credits_issued" and grant["quantity"] == 500
        assert grant["payment_id"] == paid["payment_id"]
        assert (grant["lot_id"], ACCOUNT_ID, paid["payment_id"], 500) in lots
