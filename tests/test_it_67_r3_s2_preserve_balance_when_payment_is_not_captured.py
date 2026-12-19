"""IT-67R3S2: noncaptured outcomes preserve credits and display accurate state.

Proposed normalized provider states: declined, canceled, pending, authorized.
"authorized" means authorized but uncaptured, never paid.
Verified notifications are acknowledged with HTTP 200 and persisted in the
purchase's status. GET /credit-purchases/{id}/status?customer_account_id=...
returns authorized HTML with the visible fields asserted below.

Only external identity/provider boundaries are substituted. Database, routes,
authorization and HTML are real. Playwright renders actual server HTML.
This does not exercise live provider cryptography or hosted-browser navigation.
"""
import json
from contextlib import closing
import sqlite3

import pytest
from playwright.sync_api import expect

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r3s2-merchant"


class OutcomeProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID

    def __init__(self):
        self.verified = []

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        return {
            "checkout_id": "checkout-r3s2",
            "checkout_url": "https://payments.example.test/checkout/r3s2",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": MERCHANT_ACCOUNT_ID,
        }

    def verify_notification(self, *, raw_body, signature):
        assert signature == "synthetic-verified-r3s2"
        event = json.loads(raw_body)
        self.verified.append(event)
        return event


def _credit_records():
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        return (
            db.execute("SELECT * FROM cv_credit_lots ORDER BY rowid").fetchall(),
            db.execute("SELECT * FROM cv_credit_history ORDER BY event_id").fetchall(),
        )


@pytest.mark.parametrize("outcome,label", [
    ("declined", "Payment declined"),
    ("canceled", "Payment canceled"),
    ("pending", "Payment pending"),
    ("authorized", "Authorized but uncaptured"),
], ids=["declined", "canceled", "pending", "authorized-but-uncaptured"])
def test_it_67_r3_s2_preserve_balance_when_payment_is_not_captured(
    billing_client, monkeypatch, page, outcome, label,
):
    from app.api import customer_validation_entry as entry

    provider = OutcomeProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r3s2", ACCOUNT_ID, "prior-payment", 17))
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert selected.status_code == 201
    accepted = billing_client.post(
        f"/credit-quotes/{selected.json()['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200
    quote = accepted.json()
    started = billing_client.post("/credit-checkouts", json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert started.status_code == 201
    checkout = started.json()
    purchase_url = f"/credit-purchases/{checkout['purchase_id']}"
    params = {"customer_account_id": ACCOUNT_ID}
    initial = billing_client.get(purchase_url, params=params)
    assert initial.status_code == 200
    assert initial.json()["status"] == "pending"
    before = _credit_records()
    assert CycleStore().available_credits(ACCOUNT_ID) == 17

    event = {
        "event_id": f"event-r3s2-{outcome}",
        "payment_id": "payment-r3s2",
        "status": outcome,
        "purchase_id": checkout["purchase_id"],
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        # These are the intended payment terms, not proof of capture.
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    response = billing_client.post("/payment-notifications",
        content=json.dumps(event), headers={
            "Content-Type": "application/json",
            "Payment-Signature": "synthetic-verified-r3s2",
        })
    assert provider.verified == [event]
    assert _credit_records() == before, "An uncaptured outcome must not issue or alter credits."
    assert CycleStore().available_credits(ACCOUNT_ID) == 17
    assert response.status_code == 200, (
        f"IT-67R3S2: record and acknowledge verified {outcome} outcome; "
        f"got HTTP {response.status_code}."
    )
    # Read persisted state through a separate request, not the webhook response.
    purchase = billing_client.get(purchase_url, params=params)
    assert purchase.status_code == 200
    assert purchase.json()["status"] == outcome
    assert purchase.json()["accepted_quote"] == quote
    assert billing_client.get(purchase_url + "/receipt", params=params).status_code == 409, (
        "A noncaptured purchase must not produce a paid receipt."
    )

    status_page = billing_client.get(purchase_url + "/status", params=params)
    assert status_page.status_code == 200, (
        f"IT-67R3S2: browser must show {label} and the unchanged balance; "
        f"got HTTP {status_page.status_code}."
    )
    assert status_page.headers["content-type"].startswith("text/html")
    page.set_content(status_page.text)
    for test_id, value in {
        "purchase-status": label,
        "purchase-id": checkout["purchase_id"],
        "purchase-account-id": ACCOUNT_ID,
        "available-credit-balance": "17",
        "purchase-credit-message": "No purchased credits have been issued for this purchase.",
    }.items():
        field = page.get_by_test_id(test_id)
        expect(field).to_have_count(1)
        expect(field).to_be_visible()
        expect(field).to_have_text(value)
    assert _credit_records() == before, "Reading purchase status must not change credit records."