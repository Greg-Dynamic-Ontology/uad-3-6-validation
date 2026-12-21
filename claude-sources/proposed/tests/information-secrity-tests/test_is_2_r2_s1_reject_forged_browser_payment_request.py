"""IS-2R2S1: reject forged browser payment requests before side effects.

References: IT-44, IT-67, IT-78, and IS-2R1.

Uses real HTTP routing, account authorization, and temporary SQLite storage.
The existing billing fixture substitutes the external verified-identity
boundary with a legitimate authenticated billing administrator.

The payment provider is a recording substitute. No authorization decisions,
payment-endpoint responses, or database writes are mocked.

This is a server-side request-forgery enforcement test. It submits browser
request headers directly; it does not claim to test browser CORS behavior,
SameSite cookie handling, or real WorkOS cookie verification.

No live sign-in, browser, payment, or development credits are required.
All existing files remain unchanged.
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


UNTRUSTED_ORIGIN = "https://untrusted.example"


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is2-r2s1-merchant"


def _database_snapshot():
    """Read all durable state, including quotes and payment records."""
    path = CustomerValidationStore().path.resolve()
    assert path.is_file(), "SETUP: temporary customer store is missing."

    with sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    ) as connection:
        connection.execute("BEGIN")
        return tuple(connection.iterdump())


def _credit_snapshot():
    """Independently inspect credit lots and credit history."""
    path = CustomerValidationStore().path.resolve()

    with sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    ) as connection:
        connection.execute("BEGIN")
        lots = tuple(
            connection.execute(
                "SELECT * FROM cv_credit_lots ORDER BY lot_id"
            )
        )
        history = tuple(
            connection.execute(
                "SELECT * FROM cv_credit_history ORDER BY event_id"
            )
        )
        return lots, history


@pytest.mark.parametrize(
    "forgery",
    [
        "untrusted-origin",
        "untrusted-origin-with-trusted-referer",
    ],
)
@pytest.mark.parametrize(
    "operation",
    [
        "create-quote",
        "accept-quote",
        "start-checkout",
    ],
)
def test_is_2_r2_s1_reject_forged_browser_payment_request(
    billing_client,
    monkeypatch: pytest.MonkeyPatch,
    forgery: str,
    operation: str,
) -> None:
    from app.api import customer_validation_entry as entry

    CycleStore().initialize()

    provider = Mock(name="payment_provider")
    provider.merchant_environment = "is2-test"
    provider.merchant_account_id = MERCHANT_ACCOUNT_ID
    provider.create_checkout.return_value = {
        "checkout_id": "unexpected-is2-r2-s1-checkout",
        "checkout_url": (
            "https://payments.example.test/hosted/"
            "unexpected-is2-r2-s1-checkout"
        ),
        "merchant_environment": "is2-test",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    provider.allowed_checkout_origins = ("https://payments.example.test",)
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    application_origin = str(billing_client.base_url).rstrip("/")
    legitimate_headers = {
        "Origin": application_origin,
        "Referer": application_origin + "/credit-packages",
        "Sec-Fetch-Site": "same-origin",
    }

    # Authentication and billing authority must be valid. A denial caused
    # by missing identity or permission would not prove forgery protection.
    context_response = billing_client.get(
        "/account/context",
        follow_redirects=False,
    )
    assert context_response.status_code == 200
    identity = context_response.json()
    assert identity["user_account_id"] == USER_ID
    assert identity["operating_mode"] == "standard"

    accounts = [
        account
        for account in identity["accounts"]
        if account["customer_account_id"] == ACCOUNT_ID
    ]
    assert len(accounts) == 1
    assert CustomerAccountRole.BILLING_ADMINISTRATOR.value in (
        accounts[0]["roles"]
    )

    # Establish valid terms through a legitimate same-origin request.
    created = billing_client.post(
        "/credit-quotes",
        json={
            "customer_account_id": ACCOUNT_ID,
            "package_id": "uad-credits-500",
        },
        headers=legitimate_headers,
        follow_redirects=False,
    )
    assert created.status_code == 201, (
        "SETUP: legitimate same-origin quote creation must succeed."
    )
    quote = created.json()
    quote_id = quote["quote_id"]
    assert quote_id
    assert quote["customer_account_id"] == ACCOUNT_ID
    assert quote["status"] == "offered"

    # The acceptance case retains an offered quote. Checkout receives
    # a legitimately accepted quote, so prerequisite errors cannot
    # substitute for request-forgery rejection.
    if operation == "start-checkout":
        accepted = billing_client.post(
            f"/credit-quotes/{quote_id}/accept",
            json={"customer_account_id": ACCOUNT_ID},
            headers=legitimate_headers,
            follow_redirects=False,
        )
        assert accepted.status_code == 200, (
            "SETUP: legitimate same-origin quote acceptance must succeed."
        )
        assert accepted.json()["status"] == "accepted"

    assert provider.mock_calls == [], (
        "SETUP: quote preparation must not contact the payment provider."
    )

    endpoints = {
        "create-quote": (
            "/credit-quotes",
            {
                "customer_account_id": ACCOUNT_ID,
                "package_id": "uad-credits-500",
            },
        ),
        "accept-quote": (
            f"/credit-quotes/{quote_id}/accept",
            {"customer_account_id": ACCOUNT_ID},
        ),
        "start-checkout": (
            "/credit-checkouts",
            {
                "customer_account_id": ACCOUNT_ID,
                "quote_id": quote_id,
            },
        ),
    }
    endpoint, payload = endpoints[operation]

    forged_headers = {
        "Origin": UNTRUSTED_ORIGIN,
        "Sec-Fetch-Site": "cross-site",
    }
    if forgery == "untrusted-origin-with-trusted-referer":
        # A trusted-looking Referer must not override an explicitly
        # untrusted Origin.
        forged_headers["Referer"] = (
            application_origin + "/credit-packages"
        )

    before_database = _database_snapshot()
    before_credits = _credit_snapshot()

    # Keep the same authenticated billing identity and valid payload.
    # Only the request-origin evidence is untrusted.
    response = billing_client.post(
        endpoint,
        json=payload,
        headers=forged_headers,
        follow_redirects=False,
    )

    # Inspect every required outcome before reporting failure. This makes
    # the initial RED identify both acceptance and financial side effects.
    failures = []

    if response.status_code != 403:
        failures.append(
            "expected HTTP 403 for the forged request; "
            f"received HTTP {response.status_code}"
        )

    if "location" in response.headers:
        failures.append(
            "the forged request received a redirect destination"
        )

    if provider.mock_calls:
        failures.append(
            "the forged request initiated a payment-provider operation"
        )

    if _credit_snapshot() != before_credits:
        failures.append(
            "the forged request changed credit lots or credit history"
        )

    if _database_snapshot() != before_database:
        failures.append(
            "the forged request changed durable state, including "
            "quote acceptance or purchase records"
        )

    assert not failures, (
        f"IS-2R2S1: {operation} / {forgery}: "
        + "; ".join(failures)
    )

    # Rejecting a forged request must not remove the legitimate user's
    # identity or existing account permissions.
    after_context = billing_client.get(
        "/account/context",
        follow_redirects=False,
    )
    assert after_context.status_code == 200
    assert after_context.json() == identity
    assert provider.mock_calls == []
    assert _database_snapshot() == before_database