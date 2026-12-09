"""IS-2R1S1: reject unauthenticated customer payment operations.

References: IT-44, IT-67, IT-69, and IT-78.

Uses real application routing, authorization, and temporary SQLite storage.
Reuses the existing IT-67 billing fixture to prepare legitimate account
and quote prerequisites.

The attempted unauthenticated operation uses the application's original
_verified_identity implementation with no authentication cookie.

The payment provider is a recording substitute. No real payment-provider
operation, live WorkOS sign-in, or development credit is required.

Existing feature, implementation, fixture, and test files are unchanged.
"""

from __future__ import annotations

import sqlite3
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID,
    billing_client,
)


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is2-r1s1-merchant"


def _database_snapshot():
    """Read all durable records, including quotes, purchases, and credits."""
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
    """Read credit lots and history independently of the full-store check."""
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
    "operation",
    [
        "create-quote",
        "accept-quote",
        "start-checkout",
    ],
)
def test_is_2_r1_s1_reject_unauthenticated_payment_operation(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    from app.api import customer_validation_entry as entry

    # Capture the actual authentication boundary before requesting the
    # existing fixture, which substitutes an authorized setup identity.
    real_verified_identity = entry._verified_identity
    client = request.getfixturevalue("billing_client")

    # This initializes only the fixture's temporary database.
    CycleStore().initialize()

    # Every provider method call is observable through mock_calls.
    # Configure a plausible checkout response so an authorization defect
    # cannot be hidden by an unavailable or malformed provider substitute.
    provider = Mock(name="payment_provider")
    provider.merchant_environment = "is2-test"
    provider.merchant_account_id = MERCHANT_ACCOUNT_ID
    provider.create_checkout.return_value = {
        "checkout_id": "unexpected-is2-checkout",
        "checkout_url": (
            "https://payments.example.test/hosted/unexpected-is2-checkout"
        ),
        "merchant_environment": "is2-test",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    provider.allowed_checkout_origins = ("https://payments.example.test",)
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    # Prepare a real offered quote under the fixture's authorized identity.
    # A later denial must not be explained by a missing quote or bad payload.
    created = client.post(
        "/credit-quotes",
        json={
            "customer_account_id": ACCOUNT_ID,
            "package_id": "uad-credits-500",
        },
    )
    assert created.status_code == 201, (
        "SETUP: authorized creation of a valid quote must succeed."
    )
    quote = created.json()
    quote_id = quote["quote_id"]
    assert quote_id
    assert quote["customer_account_id"] == ACCOUNT_ID
    assert quote["status"] == "offered"

    # Checkout needs an accepted quote. The acceptance case deliberately
    # retains an offered quote so an unauthorized acceptance would mutate it.
    if operation == "start-checkout":
        accepted = client.post(
            f"/credit-quotes/{quote_id}/accept",
            json={"customer_account_id": ACCOUNT_ID},
        )
        assert accepted.status_code == 200, (
            "SETUP: authorized quote acceptance must succeed."
        )
        assert accepted.json()["status"] == "accepted"

    assert provider.mock_calls == [], (
        "SETUP: preparing quotes must not contact the payment provider."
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

    # Restore production authentication behavior for the actual scenario.
    # No fake "anonymous" identity function is used for the denial.
    monkeypatch.setattr(
        entry,
        "_verified_identity",
        real_verified_identity,
    )
    client.cookies.clear()
    client.headers.pop("authorization", None)
    client.headers.pop("cookie", None)

    assert not list(client.cookies), (
        "SETUP: the request must not retain authenticated cookies."
    )

    identity = client.get(
        "/account/context",
        follow_redirects=False,
    )
    assert identity.status_code == 401, (
        "SETUP: the original authentication boundary must identify "
        "this client as unauthenticated."
    )
    assert provider.mock_calls == []

    before_database = _database_snapshot()
    before_credits = _credit_snapshot()

    response = client.post(
        endpoint,
        json=payload,
        headers={"Origin": str(client.base_url).rstrip("/")},
        follow_redirects=False,
    )

    # Check effects before checking the response: a denial response must
    # not conceal a provider call or a committed financial side effect.
    assert provider.mock_calls == [], (
        f"IS-2R1S1: unauthenticated {operation} initiated a "
        "payment-provider operation."
    )
    assert _credit_snapshot() == before_credits, (
        f"IS-2R1S1: unauthenticated {operation} changed credit lots "
        "or credit history."
    )
    assert _database_snapshot() == before_database, (
        f"IS-2R1S1: unauthenticated {operation} changed durable state. "
        "Quotes, acceptances, purchases, and financial records must "
        "remain unchanged."
    )
    assert response.status_code == 401, (
        f"IS-2R1S1: unauthenticated {operation} must be denied with "
        f"HTTP 401; received HTTP {response.status_code}. "
        "A malformed-request, missing-resource, or provider error "
        "does not establish authentication enforcement."
    )
    assert "location" not in response.headers, (
        "IS-2R1S1: an unauthenticated payment operation must not "
        "redirect the caller to checkout."
    )