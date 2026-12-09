"""IS-2R1S4: recheck billing permission after access is removed.

References: IT-44, IT-67, IT-69, and IT-78.

Uses real HTTP routing, authorization, and temporary SQLite persistence.
The existing billing fixture supplies an authenticated external identity.
Only that external identity boundary and the payment provider are substitutes.

Permission removal is a fixture transition in the temporary database.
This test verifies subsequent payment authorization, not the administrative
workflow used to change memberships.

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


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is2-r1s4-merchant"


def _database_snapshot():
    """Read complete durable state without modifying the temporary store."""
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
    "removal",
    [
        "membership-removed",
        "changed-to-reviewer",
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
def test_is_2_r1_s4_recheck_permission_after_billing_access_removed(
    billing_client,
    monkeypatch: pytest.MonkeyPatch,
    removal: str,
    operation: str,
) -> None:
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    CycleStore().initialize()

    provider = Mock(name="payment_provider")
    provider.merchant_environment = "is2-test"
    provider.merchant_account_id = MERCHANT_ACCOUNT_ID
    provider.create_checkout.return_value = {
        "checkout_id": "unexpected-is2-r1-s4-checkout",
        "checkout_url": (
            "https://payments.example.test/hosted/"
            "unexpected-is2-r1-s4-checkout"
        ),
        "merchant_environment": "is2-test",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    provider.allowed_checkout_origins = ("https://payments.example.test",)
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    # Establish the original authenticated identity and billing permission.
    original_context = billing_client.get(
        "/account/context",
        follow_redirects=False,
    )
    assert original_context.status_code == 200
    original_identity = original_context.json()
    assert original_identity["user_account_id"] == USER_ID
    assert original_identity["operating_mode"] == "standard"

    original_accounts = [
        account
        for account in original_identity["accounts"]
        if account["customer_account_id"] == ACCOUNT_ID
    ]
    assert len(original_accounts) == 1
    assert CustomerAccountRole.BILLING_ADMINISTRATOR.value in (
        original_accounts[0]["roles"]
    )

    # Create real quote evidence while permission is still valid.
    created = billing_client.post(
        "/credit-quotes",
        json={
            "customer_account_id": ACCOUNT_ID,
            "package_id": "uad-credits-500",
        },
    )
    assert created.status_code == 201, (
        "SETUP: quote creation must succeed before billing access is removed."
    )
    quote = created.json()
    quote_id = quote["quote_id"]
    assert quote_id
    assert quote["customer_account_id"] == ACCOUNT_ID
    assert quote["status"] == "offered"

    # Checkout receives a legitimately accepted quote. Acceptance receives
    # an offered quote, so an unauthorized acceptance would be detectable.
    if operation == "start-checkout":
        accepted = billing_client.post(
            f"/credit-quotes/{quote_id}/accept",
            json={"customer_account_id": ACCOUNT_ID},
        )
        assert accepted.status_code == 200, (
            "SETUP: quote acceptance must succeed before access removal."
        )
        quote = accepted.json()
        assert quote["status"] == "accepted"

    readback = billing_client.get(
        f"/credit-quotes/{quote_id}",
        params={"customer_account_id": ACCOUNT_ID},
        follow_redirects=False,
    )
    assert readback.status_code == 200
    assert readback.json() == quote
    assert provider.mock_calls == []

    # Keep the same client and authenticated identity. Change only the
    # persisted account permission, committed before the next HTTP request.
    with store.connection() as connection:
        existing = connection.execute(
            "SELECT role, active FROM entry_memberships "
            "WHERE customer_account_id=? AND user_account_id=?",
            (ACCOUNT_ID, USER_ID),
        ).fetchall()
        assert [
            (row[0], row[1]) for row in existing
        ] == [
            (CustomerAccountRole.BILLING_ADMINISTRATOR.value, 1)
        ], "SETUP: expected one active billing membership."

        if removal == "membership-removed":
            changed = connection.execute(
                "DELETE FROM entry_memberships "
                "WHERE customer_account_id=? AND user_account_id=?",
                (ACCOUNT_ID, USER_ID),
            )
        else:
            changed = connection.execute(
                "UPDATE entry_memberships SET role=? "
                "WHERE customer_account_id=? AND user_account_id=?",
                (
                    CustomerAccountRole.REVIEWER.value,
                    ACCOUNT_ID,
                    USER_ID,
                ),
            )

        assert changed.rowcount == 1, (
            "SETUP: exactly one membership must change."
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

    before_database = _database_snapshot()
    before_credits = _credit_snapshot()

    # Do not refresh /account/context before this operation. The payment
    # endpoint itself must recheck permission on its next request.
    response = billing_client.post(
        endpoint,
        json=payload,
        headers={
            "Origin": str(billing_client.base_url).rstrip("/"),
        },
        follow_redirects=False,
    )

    assert provider.mock_calls == [], (
        f"IS-2R1S4: {operation} contacted the payment provider "
        f"after billing access was removed through {removal}."
    )
    assert _credit_snapshot() == before_credits, (
        "IS-2R1S4: removed billing permission must not permit "
        "changes to credit lots or credit history."
    )
    assert _database_snapshot() == before_database, (
        "IS-2R1S4: the denied operation changed durable state "
        "after billing access was removed."
    )
    assert response.status_code == 403, (
        f"IS-2R1S4: {operation} after {removal} must return HTTP 403; "
        f"received HTTP {response.status_code}. "
        "An earlier authenticated identity or accepted quote "
        "must not preserve removed billing permission."
    )
    assert "location" not in response.headers, (
        "IS-2R1S4: denied payment access must not redirect to checkout."
    )

    # The user remains authenticated; the failure must be authorization,
    # not a substituted anonymous identity or invalidated sign-in.
    current_context = billing_client.get(
        "/account/context",
        follow_redirects=False,
    )
    assert current_context.status_code == 200
    current_identity = current_context.json()
    assert current_identity["user_account_id"] == USER_ID
    assert current_identity["operating_mode"] == "standard"

    current_accounts = [
        account
        for account in current_identity["accounts"]
        if account["customer_account_id"] == ACCOUNT_ID
    ]
    if removal == "membership-removed":
        assert current_accounts == []
    else:
        assert len(current_accounts) == 1
        assert set(current_accounts[0]["roles"]) == {
            CustomerAccountRole.REVIEWER.value
        }

    assert provider.mock_calls == []
    assert _database_snapshot() == before_database