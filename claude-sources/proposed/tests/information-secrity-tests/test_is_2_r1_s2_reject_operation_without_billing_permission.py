"""IS-2R1S2: reject payment operations without account billing permission.

References: IT-44, IT-67, IT-69, and IT-78.

Uses the existing billing fixture to prepare valid account and quote data
in a temporary SQLite database.

The attempted operation uses an authenticated identity with an active
validator or reviewer membership in the same account. Only the external
verified-identity boundary and payment provider are substitutes.

No authorization decision, HTTP response, credit balance, or database
operation is mocked. No live sign-in, payment, or development credits
are required.

All existing files remain unchanged.
"""

from __future__ import annotations

import sqlite3
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_authorization import (
    AuthorizationResult,
    CustomerAccountActivity,
    authorize_customer_activity,
)
from app.services.customer_accounts import (
    CustomerAccountMembership,
    CustomerAccountRole,
)
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID,
    billing_client,
)


USER_ID = "is2-r1-s2-nonbilling-user"
IDENTITY_ID = "is2-r1-s2-external-identity"


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is2-r1s2-merchant"


def _database_snapshot():
    """Read all durable records without modifying the temporary store."""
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
    "role_name",
    ["validator", "reviewer"],
)
@pytest.mark.parametrize(
    "operation",
    [
        "create-quote",
        "accept-quote",
        "start-checkout",
    ],
)
def test_is_2_r1_s2_reject_operation_without_billing_permission(
    billing_client,
    monkeypatch: pytest.MonkeyPatch,
    role_name: str,
    operation: str,
) -> None:
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    CycleStore().initialize()

    provider = Mock(name="payment_provider")
    provider.merchant_environment = "is2-test"
    provider.merchant_account_id = MERCHANT_ACCOUNT_ID
    provider.create_checkout.return_value = {
        "checkout_id": "unexpected-is2-r1-s2-checkout",
        "checkout_url": (
            "https://payments.example.test/hosted/"
            "unexpected-is2-r1-s2-checkout"
        ),
        "merchant_environment": "is2-test",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    provider.allowed_checkout_origins = ("https://payments.example.test",)
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    # Prepare valid purchase terms using the fixture's billing administrator.
    # Missing or unaccepted terms must not explain the later denial.
    created = billing_client.post(
        "/credit-quotes",
        json={
            "customer_account_id": ACCOUNT_ID,
            "package_id": "uad-credits-500",
        },
    )
    assert created.status_code == 201, (
        "SETUP: the billing administrator must be able to create a quote."
    )
    quote = created.json()
    quote_id = quote["quote_id"]
    assert quote_id
    assert quote["customer_account_id"] == ACCOUNT_ID
    assert quote["status"] == "offered"

    # Leave the acceptance case offered so an unauthorized acceptance
    # would cause a detectable change.
    if operation == "start-checkout":
        accepted = billing_client.post(
            f"/credit-quotes/{quote_id}/accept",
            json={"customer_account_id": ACCOUNT_ID},
        )
        assert accepted.status_code == 200, (
            "SETUP: the billing administrator must be able to accept "
            "the checkout prerequisite quote."
        )
        assert accepted.json()["status"] == "accepted"

    assert provider.mock_calls == [], (
        "SETUP: quote preparation must not contact the payment provider."
    )

    # This is an active member of the correct account, not an anonymous
    # user, an inactive member, or a member of an unrelated account.
    role = CustomerAccountRole(role_name)
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
            (
                USER_ID,
                IDENTITY_ID,
                "IS-2 Nonbilling User",
                "12025550124",
                1,
            ),
        )
        connection.execute(
            "INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
            (ACCOUNT_ID, USER_ID, role.value, 1),
        )

    membership = CustomerAccountMembership(
        human_user_id=USER_ID,
        customer_account_id=ACCOUNT_ID,
        role=role,
        active=True,
    )
    decision = authorize_customer_activity(
        membership,
        ACCOUNT_ID,
        CustomerAccountActivity.PURCHASE_VALIDATION_CREDITS,
    )
    assert decision.result is AuthorizationResult.DENIED, (
        "SETUP: the selected role must lack account billing permission."
    )

    # Supply only the external authenticated identity. UAD must resolve
    # its actual persisted membership and enforce its actual permissions.
    monkeypatch.setattr(
        entry,
        "_verified_identity",
        lambda request: {"id": IDENTITY_ID},
    )

    identity_response = billing_client.get(
        "/account/context",
        follow_redirects=False,
    )
    assert identity_response.status_code == 200, (
        "SETUP: the nonbilling user must be authenticated and linked."
    )
    identity = identity_response.json()
    assert identity["user_account_id"] == USER_ID
    assert identity["operating_mode"] == "standard"

    accounts = [
        account
        for account in identity["accounts"]
        if account["customer_account_id"] == ACCOUNT_ID
    ]
    assert len(accounts) == 1, (
        "SETUP: the authenticated user must belong to the target account."
    )
    assert set(accounts[0]["roles"]) == {role.value}, (
        "SETUP: the test user must have only the selected nonbilling role."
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

    assert provider.mock_calls == []
    before_database = _database_snapshot()
    before_credits = _credit_snapshot()

    response = billing_client.post(
        endpoint,
        json=payload,
        headers={
            "Origin": str(billing_client.base_url).rstrip("/"),
        },
        follow_redirects=False,
    )

    # A denial response must not conceal financial side effects.
    assert provider.mock_calls == [], (
        f"IS-2R1S2: {operation} by a {role_name} contacted "
        "the payment provider without billing permission."
    )
    assert _credit_snapshot() == before_credits, (
        f"IS-2R1S2: {operation} by a {role_name} changed credit "
        "lots or credit history without billing permission."
    )
    assert _database_snapshot() == before_database, (
        f"IS-2R1S2: denied {operation} changed durable account "
        "or financial state."
    )
    assert response.status_code == 403, (
        f"IS-2R1S2: authenticated {role_name} attempting {operation} "
        "without billing permission must receive HTTP 403; "
        f"received HTTP {response.status_code}. "
        "Authentication failure, malformed input, missing resources, "
        "or provider failure do not establish billing authorization."
    )
    assert "location" not in response.headers, (
        "IS-2R1S2: a denied payment operation must not redirect "
        "the caller to checkout."
    )

    # Denying billing access must not invalidate the user's legitimate
    # authenticated identity or remove the existing account membership.
    after_identity = billing_client.get(
        "/account/context",
        follow_redirects=False,
    )
    assert after_identity.status_code == 200
    assert after_identity.json() == identity
    assert _database_snapshot() == before_database