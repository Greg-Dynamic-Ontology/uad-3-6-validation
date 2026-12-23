"""IT-98R1S1. Exercise real checkout with synthetic Stripe responses only."""
import socket
from urllib.parse import parse_qs

import httpx
import pytest

from app.adapters.stripe_checkout import _StripeCheckout
from app.services.account_cycle_validation import CycleStore
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, _read_purchase, billing_client,
)


PRICE_MAP = '{"uad-credits-500":"price_IT98Standard"}'


def standard_price():
    return httpx.Response(200, json={
        "object": "price", "id": "price_IT98Standard", "active": True, "livemode": True,
        "type": "one_time", "unit_amount": 210000, "currency": "usd",
        "product": {"object": "product", "id": "prod_IT98Standard", "active": True,
                    "livemode": True, "metadata": {"package_id": "uad-credits-500"}},
    })


@pytest.fixture(params=["sandbox", "production"])
def sandbox(request, monkeypatch):
    """Override the IT-82 billing client's provider fixture before app startup."""
    mode = request.param
    live = mode == "production"
    prefix = "live" if live else "test"
    key = f"sk_{prefix}_dummyIT98"
    merchant = f"acct_IT98{prefix}"
    session = f"cs_{prefix}_IT98Synthetic"
    destination = f"https://checkout.stripe.com/c/pay/{session}"
    for name, value in {
        "PRICE_MAP": PRICE_MAP, "PROVIDER": "stripe", "ENVIRONMENT": mode, "MERCHANT_ACCOUNT_ID": merchant,
        "PROVIDER_API_KEY": key, "NOTIFICATION_SIGNING_SECRET": f"whsec_IT98{prefix}",
        "SUCCESS_URL": "https://uad.example.test/payment/return",
        "CANCEL_URL": "https://uad.example.test/payment/cancel",
    }.items():
        monkeypatch.setenv("UAD_PAYMENT_" + name, value)

    calls = []

    def respond(request):
        assert request.url.scheme == "https" and request.url.host == "api.stripe.com"
        if request.headers.get("authorization") != "Bearer " + key:
            pytest.fail("Wrong Stripe credentials for selected mode")
        if request.method == "GET" and request.url.path == "/v1/account":
            calls.append("account")
            return httpx.Response(200, json={
                "object": "account", "id": merchant, "charges_enabled": True,
            })
        if live and request.method == "GET" and request.url.path == "/v1/prices/price_IT98Standard":
            assert request.url.params["expand[]"] == "product"
            return standard_price()
        assert request.method == "POST" and request.url.path == "/v1/checkout/sessions"
        assert "account" in calls
        form = parse_qs(request.read().decode(), strict_parsing=True)
        purchase_id, = form["client_reference_id"]
        calls.append((form, _read_purchase(purchase_id)))
        return httpx.Response(200, json={
            "object": "checkout.session", "id": session, "livemode": live,
            "client_reference_id": purchase_id, "url": destination, "status": "open",
            "mode": "payment", "payment_status": "unpaid", "amount_total": 210000,
            "currency": "usd",
        })

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    return mode, merchant, destination, calls


def test_it_98_r1_s1_bind_checkout_to_one_environment(sandbox, billing_client, monkeypatch):
    mode, merchant, destination, calls = sandbox
    def offline(*args, **kwargs):
        pytest.fail("Unexpected network connection during simulated checkout")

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
    assert (quote["price_cents"], quote["currency"]) == (210000, "USD")
    response = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": f"it98-r1-s1-{mode}"},
    )
    assert response.status_code == 201, f"{mode} checkout returned HTTP {response.status_code}"
    checkout = response.json()
    assert checkout["checkout_url"] == destination
    (form, pending), = [call for call in calls if call != "account"]
    assert pending["purchase_id"] == checkout["purchase_id"]
    assert pending["merchant_environment"] == mode
    assert pending["merchant_account_id"] == merchant
    assert pending["accepted_quote"] == quote
    assert pending["checkout_id"] is None
    assert form["line_items[0][quantity]"] == ["1"]
    if mode == "production":
        assert form["line_items[0][price]"] == ["price_IT98Standard"]
        assert not any("[price_data]" in key for key in form)
    else:
        assert form["line_items[0][price_data][unit_amount]"] == ["210000"]
        assert form["line_items[0][price_data][currency]"] == ["usd"]
    assert not any(k.startswith("line_items[") and not k.startswith("line_items[0]") for k in form)
    assert _read_purchase(checkout["purchase_id"]) == {
        **pending, "checkout_id": checkout["checkout_id"], "checkout_url": destination,
    }
