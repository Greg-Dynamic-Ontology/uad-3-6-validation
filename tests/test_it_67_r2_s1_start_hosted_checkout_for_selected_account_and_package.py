"""IT-67R2S1: persist a pending purchase and associate hosted checkout.

Uses the real app and temporary SQLite store; external identity and the
payment provider are test substitutes. No live checkout or payment occurs.

Proposed additions to the checkout contract:
* POST /credit-checkouts returns purchase_id as well as the existing fields.
* GET /credit-purchases/{purchase_id}?customer_account_id=... returns the
  durable purchase: purchase_id, customer_account_id, actor_id, quote_id,
  accepted_quote (snapshot), status='pending', checkout_id, checkout_url.
* credit_purchases stores purchase_id and document (JSON) in SQLite.
* create_checkout receives purchase_id alongside its existing keyword terms.

The provider observes the committed pending record before creating checkout.
Hosted card entry is verified here as delegation to a provider-owned HTTPS
URL with no card details in the app request. Actual provider UI verification
requires a later integration test after selecting a payment provider.
"""

import json
from contextlib import closing
import sqlite3
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r2s1-merchant"


def _read_purchase(purchase_id):
    path = CustomerValidationStore().path
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='credit_purchases'"
        ).fetchone()
        if not exists:
            return None
        row = db.execute(
            "SELECT document FROM credit_purchases WHERE purchase_id=?", (purchase_id,)
        ).fetchone()
    return json.loads(row[0]) if row else None


def _credits():
    path = CustomerValidationStore().path
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return (
            db.execute("SELECT * FROM cv_credit_lots ORDER BY lot_id").fetchall(),
            db.execute("SELECT * FROM cv_credit_history ORDER BY event_id").fetchall(),
        )


class RecordingHostedProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    def __init__(self):
        self.calls = []
        self.purchase_at_call = None
        self.result = {
            "checkout_id": "provider-it67-r2-s1",
            "checkout_url": "https://payments.example.test/hosted/it67-r2-s1",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, *, customer_account_id, quote_id, package_id,
                        quantity, price_cents, currency, catalog_version,
                        purchase_id=None):
        # Optional only so the existing implementation reaches a descriptive
        # assertion instead of failing on an unexpected function signature.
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
        if purchase_id:
            self.purchase_at_call = _read_purchase(purchase_id)
        return dict(self.result)


def test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package(
    billing_client, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    CycleStore().initialize()  # Only the fixture's temporary database.
    before_credits = _credits()
    provider = RecordingHostedProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500",
    })
    assert selected.status_code == 201, "SETUP: package selection must work."
    quote = selected.json()
    accepted = billing_client.post(
        f"/credit-quotes/{quote['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200, "SETUP: quote acceptance must work."
    quote = accepted.json()
    assert quote["status"] == "accepted"
    assert (quote["quantity"], quote["price_cents"], quote["currency"]) == (500, 210000, "USD")
    assert provider.calls == []

    response = billing_client.post("/credit-checkouts", json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert response.status_code == 201, "The confirmed package must start hosted checkout."
    checkout = response.json()
    purchase_id = checkout.get("purchase_id")
    assert isinstance(purchase_id, str) and purchase_id.strip(), (
        "IT-67R2S1: checkout must identify a durably recorded pending purchase."
    )
    assert purchase_id != quote["quote_id"]
    assert checkout["customer_account_id"] == ACCOUNT_ID
    assert checkout["quote_id"] == quote["quote_id"]
    assert checkout["checkout_id"] == provider.result["checkout_id"]
    assert checkout["checkout_url"] == provider.result["checkout_url"]
    destination = urlsplit(checkout["checkout_url"])
    assert destination.scheme == "https"
    assert destination.hostname == "payments.example.test"
    assert destination.hostname != urlsplit(str(billing_client.base_url)).hostname

    assert provider.calls == [{
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "quote_id": quote["quote_id"],
        "package_id": quote["package_id"],
        "quantity": quote["quantity"],
        "price_cents": quote["price_cents"],
        "currency": quote["currency"],
        "catalog_version": quote["catalog_version"],
    }]
    pending = provider.purchase_at_call
    assert pending is not None, "Commit the pending purchase before contacting the provider."
    for field, expected in {
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "actor_id": USER_ID,
        "quote_id": quote["quote_id"],
        "accepted_quote": quote,
        "status": "pending",
    }.items():
        assert pending[field] == expected

    with TestClient(billing_client.app, follow_redirects=False) as reader:
        retrieved = reader.get(
            f"/credit-purchases/{purchase_id}",
            params={"customer_account_id": ACCOUNT_ID},
        )
        assert retrieved.status_code == 200
        purchase = retrieved.json()
        assert purchase == _read_purchase(purchase_id), "API purchase must match durable storage."
        for field in ("purchase_id", "customer_account_id", "actor_id", "quote_id",
                      "accepted_quote", "status"):
            assert purchase[field] == pending[field]
        assert purchase["checkout_id"] == checkout["checkout_id"]
        assert purchase["checkout_url"] == checkout["checkout_url"]
        again = reader.get(
            f"/credit-purchases/{purchase_id}",
            params={"customer_account_id": ACCOUNT_ID},
        )
        assert again.status_code == 200
        assert again.json() == purchase
    assert len(provider.calls) == 1, "Retrieval must not initiate another checkout."
    assert _credits() == before_credits, "Starting checkout must not issue or change credits."
