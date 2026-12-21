"""IS-2R1S3: prevent cross-account access through transaction identifiers.

References: IT-44, IT-67, IT-69, and IT-78.

Uses real HTTP routing, account authorization, purchase processing, and
temporary SQLite persistence. Only external authenticated identities and
the payment provider are substitutes.

The caller has billing permission in an active account but no membership
in the account owning the requested quote, purchase, and receipt.

No live WorkOS sign-in, payment, browser, or development credits are needed.
All existing files remain unchanged.
"""

from __future__ import annotations

import json
import sqlite3
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID,
    billing_client,
)


CALLER_ACCOUNT = "is2-r1-s3-caller-account"
CALLER_USER = "is2-r1-s3-caller-user"
CALLER_IDENTITY = "is2-r1-s3-caller-identity"

PAYMENT_ID = "is2-r1-s3-private-payment"
CHECKOUT_ID = "is2-r1-s3-private-checkout"
SIGNATURE = "synthetic-is2-r1-s3-signature"


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is2-r1s3-merchant"


def _database_snapshot():
    """Include both accounts and every financial table in the comparison."""
    path = CustomerValidationStore().path.resolve()
    assert path.is_file(), "SETUP: temporary customer store is missing."

    with sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    ) as connection:
        connection.execute("BEGIN")
        return tuple(connection.iterdump())


def _verified_test_notification(*, raw_body, signature):
    """Substitute only the external provider's verified notification."""
    assert signature == SIGNATURE
    return json.loads(raw_body)


@pytest.mark.parametrize(
    "resource",
    ["quote", "purchase", "receipt"],
)
@pytest.mark.parametrize(
    "account_selection",
    ["caller-account", "transaction-owner-account"],
)
def test_is_2_r1_s3_prevent_cross_account_transaction_access(
    billing_client,
    monkeypatch: pytest.MonkeyPatch,
    resource: str,
    account_selection: str,
) -> None:
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    cycles = CycleStore()
    cycles.initialize()

    provider = Mock(notification_header="Payment-Signature", name="payment_provider")
    provider.merchant_environment = "sandbox"
    provider.merchant_account_id = MERCHANT_ACCOUNT_ID
    provider.create_checkout.return_value = {
        "checkout_id": CHECKOUT_ID,
        "checkout_url": (
            "https://payments.example.test/checkout/is2-r1-s3"
        ),
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    provider.verify_notification.side_effect = _verified_test_notification
    provider.allowed_checkout_origins = ("https://payments.example.test",)
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    # Prepare an actual completed purchase through the existing endpoints.
    # The fixture initially supplies the owner's authorized billing identity.
    created = billing_client.post(
        "/credit-quotes",
        json={
            "customer_account_id": ACCOUNT_ID,
            "package_id": "uad-credits-100",
        },
    )
    assert created.status_code == 201, (
        "SETUP: authorized quote creation must succeed."
    )
    quote_id = created.json()["quote_id"]

    accepted = billing_client.post(
        f"/credit-quotes/{quote_id}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200
    quote = accepted.json()
    assert quote["status"] == "accepted"
    assert quote["customer_account_id"] == ACCOUNT_ID

    started = billing_client.post(
        "/credit-checkouts",
        json={
            "customer_account_id": ACCOUNT_ID,
            "quote_id": quote_id,
        },
    )
    assert started.status_code == 201, (
        "SETUP: authorized checkout must succeed."
    )
    checkout = started.json()
    purchase_id = checkout["purchase_id"]
    assert checkout["checkout_id"] == CHECKOUT_ID

    event = {
        "event_id": "is2-r1-s3-capture",
        "payment_id": PAYMENT_ID,
        "status": "captured",
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": CHECKOUT_ID,
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    captured = billing_client.post(
        "/payment-notifications",
        content=json.dumps(event),
        headers={
            "Content-Type": "application/json",
            "Payment-Signature": SIGNATURE,
        },
    )
    assert captured.status_code == 200, (
        "SETUP: the prepared purchase must have confirmed capture."
    )
    assert provider.create_checkout.call_count == 1
    assert provider.verify_notification.call_count == 1
    assert cycles.available_credits(ACCOUNT_ID) == quote["quantity"]

    paths = {
        "quote": f"/credit-quotes/{quote_id}",
        "purchase": f"/credit-purchases/{purchase_id}",
        "receipt": f"/credit-purchases/{purchase_id}/receipt",
    }
    owner_params = {"customer_account_id": ACCOUNT_ID}

    # Prove that all requested objects exist and are accessible to their owner.
    owner_quote = billing_client.get(
        paths["quote"], params=owner_params, follow_redirects=False
    )
    assert owner_quote.status_code == 200
    assert owner_quote.json()["quote_id"] == quote_id

    owner_purchase = billing_client.get(
        paths["purchase"], params=owner_params, follow_redirects=False
    )
    assert owner_purchase.status_code == 200
    assert owner_purchase.json()["status"] == "paid"
    assert owner_purchase.json()["payment_id"] == PAYMENT_ID

    owner_receipt = billing_client.get(
        paths["receipt"], params=owner_params, follow_redirects=False
    )
    assert owner_receipt.status_code == 200
    assert owner_receipt.headers["content-type"].startswith("text/html")
    assert PAYMENT_ID in owner_receipt.text
    assert purchase_id in owner_receipt.text

    # Create a separate active account and its legitimate billing administrator.
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
            (
                CALLER_USER,
                CALLER_IDENTITY,
                "IS-2 Separate Account Billing User",
                "12025550124",
                1,
            ),
        )
        connection.execute(
            "INSERT INTO entry_accounts VALUES (?, ?, ?)",
            (CALLER_ACCOUNT, "IS-2 Separate Account", 1),
        )
        connection.execute(
            "INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
            (
                CALLER_ACCOUNT,
                CALLER_USER,
                CustomerAccountRole.BILLING_ADMINISTRATOR.value,
                1,
            ),
        )

    monkeypatch.setattr(
        entry,
        "_verified_identity",
        lambda request: {"id": CALLER_IDENTITY},
    )

    identity_response = billing_client.get(
        "/account/context", follow_redirects=False
    )
    assert identity_response.status_code == 200
    identity = identity_response.json()
    assert identity["user_account_id"] == CALLER_USER
    assert identity["operating_mode"] == "standard"

    caller_accounts = [
        account
        for account in identity["accounts"]
        if account["customer_account_id"] == CALLER_ACCOUNT
    ]
    assert len(caller_accounts) == 1
    assert set(caller_accounts[0]["roles"]) == {
        CustomerAccountRole.BILLING_ADMINISTRATOR.value
    }
    assert not any(
        account["customer_account_id"] == ACCOUNT_ID
        for account in identity["accounts"]
    ), "SETUP: the caller must have no membership in the owner's account."

    # A successful billing operation in the caller's own account establishes
    # that the later denial is account isolation, not lack of billing authority.
    own_quote = billing_client.post(
        "/credit-quotes",
        json={
            "customer_account_id": CALLER_ACCOUNT,
            "package_id": "uad-credits-100",
        },
    )
    assert own_quote.status_code == 201, (
        "SETUP: the caller must have working billing permission "
        "in the caller's own account."
    )
    assert own_quote.json()["customer_account_id"] == CALLER_ACCOUNT
    assert cycles.available_credits(CALLER_ACCOUNT) == 0

    selected_account = (
        CALLER_ACCOUNT
        if account_selection == "caller-account"
        else ACCOUNT_ID
    )
    expected_status = (
        404 if account_selection == "caller-account" else 403
    )

    before_database = _database_snapshot()
    before_calls = list(provider.mock_calls)
    before_balances = (
        cycles.available_credits(ACCOUNT_ID),
        cycles.available_credits(CALLER_ACCOUNT),
    )

    response = billing_client.get(
        paths[resource],
        params={"customer_account_id": selected_account},
        follow_redirects=False,
    )

    assert provider.mock_calls == before_calls, (
        "IS-2R1S3: cross-account retrieval must not initiate "
        "any payment-provider operation."
    )
    assert _database_snapshot() == before_database, (
        "IS-2R1S3: cross-account retrieval altered account or financial state."
    )
    assert (
        cycles.available_credits(ACCOUNT_ID),
        cycles.available_credits(CALLER_ACCOUNT),
    ) == before_balances, (
        "IS-2R1S3: the request changed one of the account balances."
    )
    assert response.status_code == expected_status, (
        f"IS-2R1S3: requesting another account's {resource} using "
        f"{account_selection} must return HTTP {expected_status}; "
        f"received HTTP {response.status_code}."
    )
    assert "location" not in response.headers, (
        "IS-2R1S3: denied access must not redirect to the protected object."
    )

    # The denial must contain an error, not a transaction or receipt payload.
    assert response.headers.get("content-type", "").startswith(
        "application/json"
    )
    denial = response.json()
    assert isinstance(denial, dict)
    assert set(denial) == {"detail"}
    assert isinstance(denial["detail"], str)
    assert denial["detail"].strip()

    for protected_value in (
        quote_id,
        purchase_id,
        PAYMENT_ID,
        CHECKOUT_ID,
        ACCOUNT_ID,
    ):
        assert protected_value not in response.text, (
            "IS-2R1S3: the denial disclosed protected transaction "
            "or owner-account details."
        )

    # The caller's legitimate account access remains intact.
    own_readback = billing_client.get(
        f"/credit-quotes/{own_quote.json()['quote_id']}",
        params={"customer_account_id": CALLER_ACCOUNT},
        follow_redirects=False,
    )
    assert own_readback.status_code == 200
    assert own_readback.json() == own_quote.json()
    assert provider.mock_calls == before_calls
    assert _database_snapshot() == before_database