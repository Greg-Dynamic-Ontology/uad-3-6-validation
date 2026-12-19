"""IT-67R3S1: confirmed package credits, ledger, and customer receipt.

Proposed customer contract: GET /credit-purchases/{id}/receipt with the
customer_account_id query returns an authorized HTML receipt, with the visible
data-testid fields asserted below. The receipt includes the current available
credit balance. This scenario interprets receipt delivery as an in-app receipt,
not email delivery.

Merchant identity is explicit (IS-3R2S1 contract): provider.merchant_account_id
and merchant_environment identify the configured merchant, the checkout result
returns both, and the verified capture event carries both. Nothing relies on a
default merchant account or on environment fallback.

Real application routes, authorization and temporary SQLite persistence are used.
Only external identity and provider verification are substituted. Playwright
renders the server's actual HTML; this does not test live hosted checkout,
provider signature cryptography, email delivery, or browser navigation wiring.
"""
import json
from contextlib import closing
import sqlite3
from decimal import Decimal

import pytest
from playwright.sync_api import expect

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


class CaptureProvider:
    merchant_environment = "sandbox"
    merchant_account_id = "it67-r3s1-merchant"

    def __init__(self):
        self.verified = []

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        return {
            "checkout_id": "checkout-r3s1",
            "checkout_url": "https://payments.example.test/checkout/r3s1",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    def verify_notification(self, *, raw_body, signature):
        assert signature == "synthetic-verified-r3s1"
        event = json.loads(raw_body)
        self.verified.append(event)
        return event


def _records():
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        lots = db.execute("SELECT lot_id, account_id, payment_id, remaining FROM cv_credit_lots ORDER BY rowid").fetchall()
        history = db.execute("SELECT document FROM cv_credit_history ORDER BY event_id").fetchall()
    return lots, [json.loads(row[0]) for row in history]


@pytest.mark.parametrize("credits,price_cents", [
    (100, 50000), (500, 210000), (1000, 400000),
], ids=["100-credits", "500-credits", "1000-credits"])
def test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once(
    billing_client, monkeypatch, page, credits, price_cents,
):
    from app.api import customer_validation_entry as entry

    provider = CaptureProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r3s1", ACCOUNT_ID, "prior-payment", 7))
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": f"uad-credits-{credits}",
    })
    assert selected.status_code == 201
    accepted = billing_client.post(
        f"/credit-quotes/{selected.json()['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200
    quote = accepted.json()
    assert (quote["quantity"], quote["price_cents"], quote["currency"]) == (credits, price_cents, "USD")
    started = billing_client.post("/credit-checkouts", json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert started.status_code == 201
    checkout = started.json()
    purchase_id = checkout["purchase_id"]
    pending = billing_client.get(f"/credit-purchases/{purchase_id}",
                                params={"customer_account_id": ACCOUNT_ID})
    assert pending.status_code == 200
    assert pending.json()["status"] == "pending"
    assert pending.json()["accepted_quote"] == quote
    before = _records()
    assert before == ([("prior-r3s1", ACCOUNT_ID, "prior-payment", 7)], [])

    event = {
        "event_id": "capture-r3s1", "payment_id": "payment-r3s1",
        "status": "captured", "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID, "checkout_id": checkout["checkout_id"],
        "amount_cents": price_cents, "currency": "USD",
        "merchant_environment": provider.merchant_environment,
        "merchant_account_id": provider.merchant_account_id,
    }
    for _ in range(2):
        response = billing_client.post("/payment-notifications",
            content=json.dumps(event), headers={
                "Content-Type": "application/json",
                "Payment-Signature": "synthetic-verified-r3s1",
            })
        assert response.status_code == 200, (
            f"IT-67R3S1: verified captured payment must be processed; got {response.status_code}."
        )
    assert provider.verified == [event, event]
    lots, history = _records()
    assert len(lots) == 2
    assert lots[0] == before[0][0]
    assert lots[1][1:] == (ACCOUNT_ID, event["payment_id"], credits)
    assert CycleStore().available_credits(ACCOUNT_ID) == 7 + credits
    assert len(history) == 1, "Exactly one issuance must be recorded."
    for field, value in {
        "purchase_id": purchase_id, "payment_id": event["payment_id"],
        "customer_account_id": ACCOUNT_ID, "quantity": credits,
        "catalog_version": quote["catalog_version"], "lot_id": lots[1][0],
    }.items():
        assert history[0][field] == value
    paid = billing_client.get(f"/credit-purchases/{purchase_id}",
                             params={"customer_account_id": ACCOUNT_ID})
    assert paid.status_code == 200
    assert paid.json()["status"] == "paid"
    assert paid.json()["accepted_quote"] == quote

    receipt = billing_client.get(f"/credit-purchases/{purchase_id}/receipt",
                                params={"customer_account_id": ACCOUNT_ID})
    assert receipt.status_code == 200, (
        "IT-67R3S1: the customer must receive an HTML payment receipt "
        f"showing the updated available-credit balance; got HTTP {receipt.status_code}."
    )
    assert receipt.headers["content-type"].startswith("text/html")
    # Rendering uses the unmodified server response, not a test-built page.
    page.set_content(receipt.text)
    for test_id, value in {
        "receipt-purchase-id": purchase_id,
        "receipt-payment-id": event["payment_id"],
        "receipt-account-id": ACCOUNT_ID,
        "receipt-credit-quantity": str(credits),
        "receipt-currency": "USD",
        "receipt-catalog-version": str(quote["catalog_version"]),
        "available-credit-balance": str(7 + credits),
    }.items():
        field = page.get_by_test_id(test_id)
        expect(field).to_have_count(1)
        expect(field).to_be_visible()
        expect(field).to_have_text(value)
    receipt_id = page.get_by_test_id("receipt-id")
    expect(receipt_id).to_be_visible()
    assert receipt_id.inner_text().strip(), "Receipt needs a durable identity."
    amount = page.get_by_test_id("receipt-amount-paid")
    expect(amount).to_be_visible()
    assert Decimal(amount.inner_text().strip().removeprefix("$").replace(",", "")) == Decimal(price_cents) / 100
    assert _records() == (lots, history), "Reading the receipt must not issue credits."

MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id
