"""IT-98R4S1. Compare IT-78 with simulated live Stripe prices and checkout.

Proposed UAD_PAYMENT_PRICE_MAP: JSON mapping package codes to Stripe Price IDs.
"""
import json
import socket
from urllib.parse import parse_qs

import httpx
import pytest
from lxml import html

from app.adapters.stripe_checkout import _StripeCheckout
from app.services.account_cycle_validation import CycleStore
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, _read_purchase, billing_client,
)

# Independent IT-78 expectations in credits and US cents.
APPROVED = {
    "uad-credits-100": (100, 50000),
    "uad-credits-500": (500, 210000),
    "uad-credits-1000": (1000, 400000),
}
PRICE_IDS = dict(zip(APPROVED, ("price_IT98Alpha", "price_IT98Beta", "price_IT98Gamma")))


@pytest.fixture
def sandbox(monkeypatch):
    merchant = "acct_IT98Catalog"
    key = "sk_live_dummyIT98Catalog"
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.delenv("UAD_PAYMENT_PAYOUT_DESTINATION_ID", raising=False)
    for name, value in {
        "PROVIDER": "stripe", "ENVIRONMENT": "production", "MERCHANT_ACCOUNT_ID": merchant,
        "PROVIDER_API_KEY": key, "NOTIFICATION_SIGNING_SECRET": "whsec_IT98Catalog",
        "SUCCESS_URL": "https://uad.example.test/payment/return",
        "CANCEL_URL": "https://uad.example.test/payment/cancel",
        "PRICE_MAP": json.dumps(PRICE_IDS),
    }.items():
        monkeypatch.setenv("UAD_PAYMENT_" + name, value)

    prices = {}
    products = {}
    for package, price_id in PRICE_IDS.items():
        product_id = price_id.replace("price_", "prod_")
        products[product_id] = {
            "object": "product", "id": product_id, "active": True, "livemode": True,
            "metadata": {"package_id": package},
        }
        prices[price_id] = {
            "object": "price", "id": price_id, "product": product_id,
            "type": "one_time", "active": True, "livemode": True,
            "currency": "usd", "unit_amount": APPROVED[package][1],
        }
    seen = set()
    sessions = []

    def respond(request):
        assert request.url.scheme == "https" and request.url.host == "api.stripe.com"
        if request.headers.get("authorization") != "Bearer " + key:
            pytest.fail("Wrong merchant credential")
        path = request.url.path
        if request.method == "GET":
            identifier = path.rsplit("/", 1)[-1]
            if path == "/v1/account":
                return httpx.Response(200, json={
                    "object": "account", "id": merchant, "charges_enabled": True,
                })
            if path.startswith("/v1/prices/"):
                price = prices[identifier].copy()
                seen.add(identifier)
                if "product" in request.url.params.get_list("expand[]"):
                    seen.add(price["product"])
                    price["product"] = products[price["product"]]
                return httpx.Response(200, json=price)
            if path.startswith("/v1/products/"):
                seen.add(identifier)
                return httpx.Response(200, json=products[identifier])
        assert request.method == "POST" and path == "/v1/checkout/sessions"
        form = parse_qs(request.read().decode(), strict_parsing=True)
        purchase_id, = form["client_reference_id"]
        sessions.append((form, _read_purchase(purchase_id), seen.copy()))
        price_id = form.get("line_items[0][price]", [None])[0]
        if price_id not in prices:
            return httpx.Response(400, json={"error": {"message": "Expected mapped Price ID"}})
        price = prices[price_id]
        return httpx.Response(200, json={
            "object": "checkout.session", "id": "cs_live_IT98Catalog", "livemode": True,
            "client_reference_id": purchase_id, "status": "open", "mode": "payment",
            "url": "https://checkout.stripe.com/c/pay/cs_live_IT98Catalog",
            "payment_status": "unpaid", "amount_total": price["unit_amount"], "currency": price["currency"],
        })

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    return sessions, prices


@pytest.mark.parametrize("package", APPROVED)
def test_match_the_live_catalog_to_the_server(package, sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected network access during simulated catalog checkout")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    CycleStore().initialize()
    sessions, prices = sandbox
    quantity, cents = APPROVED[package]
    account = {"customer_account_id": ACCOUNT_ID}
    page = billing_client.get("/credit-packages", params=account)
    assert page.status_code == 200
    doc = html.fromstring(page.content)
    assert doc.xpath('//*[@data-testid="catalog-currency"]/text()') == ["USD"]
    rows = doc.xpath('//tr[@data-testid="credit-package"]')
    assert sorted(row.findtext("th") for row in rows) == sorted(APPROVED)
    row, = [row for row in rows if row.findtext("th") == package]
    assert row.xpath("td/text()") == [f"{quantity:,}", f"${cents / 100:,.2f}"]

    selected = billing_client.post("/credit-quotes", json={**account, "package_id": package})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    assert quote["package_id"] == package
    assert (quote["quantity"], quote["price_cents"], quote["currency"]) == (quantity, cents, "USD")
    checkout = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": f"it98-catalog-{package}"},
    )
    assert len(sessions) == 1, f"Expected one checkout request, got HTTP {checkout.status_code}"
    form, pending, seen = sessions[0]
    assert pending["accepted_quote"] == quote
    price_id = PRICE_IDS[package]
    assert form.get("line_items[0][price]") == [price_id], f"{package} missing mapped live Stripe price"
    assert {price_id, prices[price_id]["product"]} <= seen
    assert form["line_items[0][quantity]"] == ["1"]
    assert not any(k.startswith("line_items[") and k not in {
        "line_items[0][quantity]", "line_items[0][price]",
    } for k in form)
    assert checkout.status_code == 201
    stored = _read_purchase(checkout.json()["purchase_id"])
    assert stored["accepted_quote"] == quote and stored["checkout_id"] == checkout.json()["checkout_id"]
