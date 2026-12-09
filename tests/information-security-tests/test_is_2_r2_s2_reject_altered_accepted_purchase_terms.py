"""IS-2R2S2: reject substitution of recorded accepted purchase terms.

Traceability: IS-2R2S2, IT-67, IT-78.
Uses the historical billing fixture unchanged, real HTTP routes, real account
authorization, and temporary SQLite storage. Only the external identity
boundary (in that fixture) and payment provider are substituted.

Quote identity is bound to an established purchase request key. Selecting
another accepted quote with a new key is not itself a forgery.
No live authentication, payment, or development credits are needed.
"""

from __future__ import annotations

import sqlite3
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID,
    USER_ID,
    billing_client,
)


OTHER_ACCOUNT = "is2-r2-s2-other-authorized-account"
REQUEST_KEY = "is2-r2-s2-original-purchase"


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is2-r2s2-merchant"


def _snapshot():
    path = CustomerValidationStore().path.resolve()
    assert path.is_file(), "SETUP: temporary store must exist."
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


def _accepted_quote(client, headers, package_id):
    created = client.post(
        "/credit-quotes",
        json={"customer_account_id": ACCOUNT_ID, "package_id": package_id},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    offered = created.json()
    response = client.post(
        f"/credit-quotes/{offered['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    accepted = response.json()
    assert accepted["status"] == "accepted"
    assert accepted["accepted_by"] == USER_ID
    assert accepted["accepted_at"]
    for field in (
        "quote_id", "customer_account_id", "package_id", "quantity",
        "price_cents", "currency", "catalog_version", "created_at", "expires_at",
    ):
        assert accepted[field] == offered[field]
    return accepted


@pytest.mark.parametrize(
    "term,expected_status",
    [
        ("customer-account", 404),
        ("package-quantity", 422),
        ("price", 422),
        ("currency", 422),
        ("quote-identity", 409),
    ],
)
def test_is_2_r2_s2_reject_altered_accepted_purchase_terms(
    billing_client, monkeypatch, term, expected_status,
):
    from app.api import customer_validation_entry as entry

    CycleStore().initialize()
    # Authorize both accounts so account substitution cannot pass merely
    # because the caller lacks permission in the substituted account.
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                   (OTHER_ACCOUNT, "IS-2 second authorized account", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (OTHER_ACCOUNT, USER_ID,
                    CustomerAccountRole.BILLING_ADMINISTRATOR.value, 1))

    context = billing_client.get("/account/context")
    assert context.status_code == 200
    identity = context.json()
    assert identity["user_account_id"] == USER_ID
    assert identity["operating_mode"] == "standard"
    for account_id in (ACCOUNT_ID, OTHER_ACCOUNT):
        account = next(a for a in identity["accounts"]
                       if a["customer_account_id"] == account_id)
        assert CustomerAccountRole.BILLING_ADMINISTRATOR.value in account["roles"]

    origin = str(billing_client.base_url).rstrip("/")
    headers = {"Origin": origin, "Referer": origin + "/credit-packages",
               "Sec-Fetch-Site": "same-origin"}
    provider = Mock(name="payment_provider")
    provider.merchant_environment = "is2-test"
    provider.merchant_account_id = MERCHANT_ACCOUNT_ID
    provider.create_checkout.return_value = {
        "checkout_id": "is2-r2-s2-checkout",
        "checkout_url": "https://payments.example.test/hosted/is2-r2-s2",
        "merchant_environment": "is2-test",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    provider.allowed_checkout_origins = ("https://payments.example.test",)
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    quote = _accepted_quote(billing_client, headers, "uad-credits-500")
    alternative = _accepted_quote(billing_client, headers, "uad-credits-1000")
    assert alternative["quote_id"] != quote["quote_id"]
    assert provider.mock_calls == []
    credits_before = _credits()

    payload = {"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]}
    checkout_headers = {**headers, "Idempotency-Key": REQUEST_KEY}
    original = billing_client.post(
        "/credit-checkouts", json=payload, headers=checkout_headers,
    )
    assert original.status_code == 201, original.text
    purchase_id = original.json()["purchase_id"]
    provider.create_checkout.assert_called_once_with(
        purchase_id=purchase_id,
        **{field: quote[field] for field in (
            "customer_account_id", "quote_id", "package_id", "quantity",
            "price_cents", "currency", "catalog_version",
        )},
    )
    assert len(provider.mock_calls) == 1
    assert _credits() == credits_before, "Starting checkout must not issue credits."

    substitutions = {
        "customer-account": ("customer_account_id", OTHER_ACCOUNT),
        "package-quantity": ("quantity", quote["quantity"] + 1),
        "price": ("price_cents", quote["price_cents"] - 1),
        "currency": ("currency", "EUR" if quote["currency"] != "EUR" else "USD"),
        "quote-identity": ("quote_id", alternative["quote_id"]),
    }
    field, value = substitutions[term]
    conflicting = {**payload, field: value}
    before = _snapshot()
    calls_before = list(provider.mock_calls)
    response = billing_client.post(
        "/credit-checkouts", json=conflicting, headers=checkout_headers,
    )

    failures = []
    if response.status_code != expected_status:
        failures.append(f"expected HTTP {expected_status}, got {response.status_code}")
    if "location" in response.headers:
        failures.append("conflicting request received a redirect")
    if provider.mock_calls != calls_before:
        failures.append("conflicting request contacted the payment provider")
    if _credits() != credits_before:
        failures.append("credit balances or history changed")
    if _snapshot() != before:
        failures.append("durable state changed")
    assert not failures, f"IS-2R2S2 / {term}: " + "; ".join(failures)

    for expected in (quote, alternative):
        stored = billing_client.get(
            f"/credit-quotes/{expected['quote_id']}",
            params={"customer_account_id": ACCOUNT_ID},
        )
        assert stored.status_code == 200
        assert stored.json() == expected, "Accepted quote evidence must remain unchanged."

    # A rejected substitution must not corrupt legitimate retry handling.
    replay = billing_client.post(
        "/credit-checkouts", json=payload, headers=checkout_headers,
    )
    assert replay.status_code == 201
    assert replay.json() == original.json()
    assert provider.mock_calls == calls_before
    assert _credits() == credits_before
    assert _snapshot() == before
