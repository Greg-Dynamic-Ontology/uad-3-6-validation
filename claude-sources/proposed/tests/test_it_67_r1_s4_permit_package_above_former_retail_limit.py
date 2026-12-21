"""IT-67R1S4: approved high-value packages can proceed to checkout.

Checkout boundary:
POST /credit-checkouts with {customer_account_id, quote_id} returns 201:
{purchase_id, customer_account_id, quote_id, checkout_url}.

Provider port in customer_validation_entry:
_checkout_provider.create_checkout(purchase_id=..., customer_account_id=..., quote_id=...,
    package_id=..., quantity=..., price_cents=..., currency=...,
    catalog_version=...) -> {checkout_id, checkout_url}.

The recording provider replaces only the external service. Real application
routing, account authorization, quote acceptance and price selection execute.
No live payment, browser sign-in, or development-credit replenishment is needed.
The provider port does not select a payment vendor.

Each package alone exceeds both former $1,500 limits, even with no prior
balance or same-day purchases. Full hosted-checkout lifecycle coverage follows
under IT-67R2S1; this test checks that these packages reach the provider at
catalog price and receive a usable checkout destination.
"""

from urllib.parse import urlsplit

import pytest

from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, billing_client,
)


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r1s4-merchant"


class RecordingCheckoutProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    def __init__(self):
        self.calls = []
        self.result = {
            "checkout_id": "it67-r1-s4-checkout",
            "checkout_url": "https://payments.example.test/checkout/it67-r1-s4",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, *, purchase_id, customer_account_id, quote_id, package_id,
                        quantity, price_cents, currency, catalog_version):
        self.calls.append({
            "purchase_id": purchase_id,
            "customer_account_id": customer_account_id,
            "quote_id": quote_id,
            "package_id": package_id,
            "quantity": quantity,
            "price_cents": price_cents,
            "currency": currency,
            "catalog_version": catalog_version,
        })
        return dict(self.result)


@pytest.mark.parametrize(
    "credits, price_cents",
    [(500, 210000), (1000, 400000)],
    ids=["500-credits-2100-USD", "1000-credits-4000-USD"],
)
def test_it_67_r1_s4_permit_package_above_former_retail_limit(
    billing_client, monkeypatch, credits, price_cents,
):
    from app.api import customer_validation_entry as entry

    provider = RecordingCheckoutProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider, raising=False)
    package_id = f"uad-credits-{credits}"
    assert price_cents > 150000

    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": package_id,
    })
    assert selected.status_code == 201, "SETUP: selecting an approved package must create a quote."
    quote = selected.json()
    assert quote["quantity"] == credits
    assert quote["price_cents"] == price_cents
    assert quote["currency"] == "USD"
    assert quote["catalog_version"]
    accepted = billing_client.post(
        f"/credit-quotes/{quote['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200, "SETUP: current quote acceptance must work."
    accepted_quote = accepted.json()
    assert accepted_quote["status"] == "accepted"
    assert provider.calls == [], "Quote selection and acceptance must not start checkout."

    checkout = billing_client.post("/credit-checkouts", json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert checkout.status_code == 201, (
        f"IT-67R1S4: the approved {credits}-credit package at {price_cents} "
        "USD cents must proceed to checkout without the former $1,500 "
        f"balance or daily loaded-value limits; got HTTP {checkout.status_code}."
    )
    result = checkout.json()
    purchase_id = result.get("purchase_id")
    assert isinstance(purchase_id, str) and purchase_id.strip()
    assert purchase_id != quote["quote_id"]
    assert result["customer_account_id"] == ACCOUNT_ID
    assert result["quote_id"] == quote["quote_id"]
    assert result["checkout_url"] == provider.result["checkout_url"]
    assert urlsplit(result["checkout_url"]).scheme == "https"
    assert provider.calls == [{
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "quote_id": quote["quote_id"],
        "package_id": package_id,
        "quantity": credits,
        "price_cents": price_cents,
        "currency": "USD",
        "catalog_version": quote["catalog_version"],
    }], "Start one checkout for the whole package at its recorded catalog price."
    saved = billing_client.get(
        f"/credit-quotes/{quote['quote_id']}",
        params={"customer_account_id": ACCOUNT_ID},
    )
    assert saved.status_code == 200
    assert saved.json() == accepted_quote, "Checkout must not rewrite the accepted quote."
