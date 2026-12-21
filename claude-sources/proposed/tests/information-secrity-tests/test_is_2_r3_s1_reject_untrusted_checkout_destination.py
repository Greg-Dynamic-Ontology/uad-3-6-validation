"""IS-2R3S1: hosted checkout must obey server-controlled provider policy.

New integration contract specified by this test:
* provider.allowed_checkout_origins is a collection of approved exact origins;
* rejected provider destinations return HTTP 502;
* the pending purchase records checkout_failure.code as
  'untrusted_checkout_destination', without storing a usable checkout URL.

The policy is configured on the server-side provider adapter, never in the
customer request. No network calls, real payments, or live sign-in occur.
Historical IT-67 fixtures and all existing files remain unchanged.
"""

import json
import sqlite3
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


APPROVED = "https://payments.example.test"


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is2-r3s1-merchant"


def _state():
    path = CustomerValidationStore().path.resolve()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        return tuple(db.iterdump())


def _credits():
    path = CustomerValidationStore().path.resolve()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        return (
            tuple(db.execute("SELECT * FROM cv_credit_lots ORDER BY lot_id")),
            tuple(db.execute("SELECT * FROM cv_credit_history ORDER BY event_id")),
        )


def _setup(client, monkeypatch, destination):
    from app.api import customer_validation_entry as entry

    CycleStore().initialize()
    origin = str(client.base_url).rstrip("/")
    headers = {"Origin": origin, "Referer": origin + "/credit-packages",
               "Sec-Fetch-Site": "same-origin", "Idempotency-Key": "is2-r3-s1-checkout"}
    provider = Mock(name="configured_provider")
    provider.merchant_environment = "is2-test"
    provider.merchant_account_id = MERCHANT_ACCOUNT_ID
    provider.allowed_checkout_origins = (APPROVED,)
    provider.create_checkout.return_value = {
        "checkout_id": "is2-r3-s1-provider-checkout",
        "checkout_url": destination,
        "merchant_environment": "is2-test",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    created = client.post("/credit-quotes", headers=headers, json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500",
    })
    assert created.status_code == 201, created.text
    quote_id = created.json()["quote_id"]
    accepted = client.post(f"/credit-quotes/{quote_id}/accept", headers=headers,
                           json={"customer_account_id": ACCOUNT_ID})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    assert provider.mock_calls == []
    return provider, headers, accepted.json()


@pytest.mark.parametrize("destination", [
    "https://untrusted.example/hosted/payment",
    "https://payments.example.test.untrusted.example/hosted/payment",
    "https://sub.payments.example.test/hosted/payment",
    "https://payments.example.test:444/hosted/payment",
    "http://payments.example.test/hosted/payment",
    "https://payments.example.test@untrusted.example/hosted/payment",
])
def test_is_2_r3_s1_reject_untrusted_checkout_destination(billing_client, monkeypatch, destination):
    provider, headers, quote = _setup(billing_client, monkeypatch, destination)
    before_credits = _credits()
    response = billing_client.post("/credit-checkouts", headers=headers, json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    failures = []
    if response.status_code != 502:
        failures.append(f"expected HTTP 502, received {response.status_code}")
    if "location" in response.headers or destination in response.text:
        failures.append("untrusted destination was returned to the customer")
    if _credits() != before_credits:
        failures.append("credit lots or history changed")
    assert provider.create_checkout.call_count == 1
    assert len(provider.mock_calls) == 1
    terms = provider.create_checkout.call_args.kwargs
    assert terms == {
        "purchase_id": terms["purchase_id"],
        **{field: quote[field] for field in (
            "customer_account_id", "quote_id", "package_id", "quantity",
            "price_cents", "currency", "catalog_version",
        )},
    }
    path = CustomerValidationStore().path.resolve()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        rows = db.execute("SELECT document FROM credit_purchases").fetchall()
    assert len(rows) == 1, "Retain the attempted purchase for reconciliation."
    purchase = json.loads(rows[0][0])
    assert purchase["purchase_id"] == terms["purchase_id"]
    assert purchase["customer_account_id"] == ACCOUNT_ID
    assert purchase["accepted_quote"] == quote
    if purchase.get("checkout_url"):
        failures.append("purchase retained a usable untrusted checkout URL")
    error = purchase.get("checkout_failure")
    if not isinstance(error, dict) or error.get("code") != "untrusted_checkout_destination":
        failures.append("purchase lacks the recorded destination-policy integration failure")
    assert not failures, "IS-2R3S1: " + "; ".join(failures)

    # Retrying may remain blocked but must never replay the unsafe destination.
    retry = billing_client.post("/credit-checkouts", headers=headers, json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert retry.status_code in (409, 502)
    assert "location" not in retry.headers
    assert destination not in retry.text
    assert _credits() == before_credits


def test_is_2_r3_s1_accept_approved_checkout_destination(billing_client, monkeypatch):
    destination = APPROVED + "/hosted/approved-checkout"
    provider, headers, quote = _setup(billing_client, monkeypatch, destination)
    before = _credits()
    response = billing_client.post("/credit-checkouts", headers=headers, json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert response.status_code == 201, response.text
    assert response.json()["checkout_url"] == destination
    assert response.json()["quote_id"] == quote["quote_id"]
    assert response.json()["customer_account_id"] == ACCOUNT_ID
    assert provider.create_checkout.call_count == 1
    assert _credits() == before


@pytest.mark.parametrize("override", [
    {"checkout_url": "https://untrusted.example/checkout"},
    {"allowed_checkout_origins": ["https://untrusted.example"]},
])
def test_is_2_r3_s1_customer_cannot_override_destination_policy(billing_client, monkeypatch, override):
    provider, headers, quote = _setup(billing_client, monkeypatch, APPROVED + "/hosted/ok")
    before = _state()
    response = billing_client.post("/credit-checkouts", headers=headers, json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"], **override,
    })
    assert response.status_code == 422, response.text
    assert "location" not in response.headers
    assert provider.mock_calls == []
    assert provider.allowed_checkout_origins == (APPROVED,)
    assert _state() == before
