"""IS-2R2S3: retry keys never substitute for account authorization.

Uses real routes, authorization, and a temporary store through the unchanged
IT-67 billing fixture. Only external identity verification and the payment
provider are substituted. No live sign-in, payments, or credits are needed.
Identical key strings may identify independent purchases in different accounts.
"""

import sqlite3
from unittest.mock import Mock

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


OTHER_ACCOUNT = "is2-r2-s3-other-account"
OTHER_USER = "is2-r2-s3-other-user"
OTHER_IDENTITY = "is2-r2-s3-other-identity"
KEY = "is2-r2-s3-shared-key-string"


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is2-r2s3-merchant"


def _snapshot():
    path = CustomerValidationStore().path.resolve()
    assert path.is_file()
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


def _quote(client, headers, account):
    response = client.post("/credit-quotes", headers=headers, json={
        "customer_account_id": account, "package_id": "uad-credits-500",
    })
    assert response.status_code == 201, response.text
    quote_id = response.json()["quote_id"]
    accepted = client.post(f"/credit-quotes/{quote_id}/accept", headers=headers,
                           json={"customer_account_id": account})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    return accepted.json()


def _context(client, account, user):
    response = client.get("/account/context")
    assert response.status_code == 200
    context = response.json()
    assert context["user_account_id"] == user
    assert context["operating_mode"] == "standard"
    assert {a["customer_account_id"] for a in context["accounts"]} == {account}
    assert CustomerAccountRole.BILLING_ADMINISTRATOR.value in context["accounts"][0]["roles"]


@pytest.mark.parametrize("claimed_account,expected_status", [
    pytest.param(ACCOUNT_ID, 403, id="claim-original-account"),
    pytest.param(OTHER_ACCOUNT, 404, id="foreign-quote-under-own-account"),
])
def test_is_2_r2_s3_bind_retry_identity_to_account_and_purchase(
    billing_client, monkeypatch, claimed_account, expected_status,
):
    from app.api import customer_validation_entry as entry

    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (OTHER_USER, OTHER_IDENTITY, "IS-2 Other Billing User", "12025550124", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                   (OTHER_ACCOUNT, "IS-2 Other Account", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (OTHER_ACCOUNT, OTHER_USER,
                    CustomerAccountRole.BILLING_ADMINISTRATOR.value, 1))

    origin = str(billing_client.base_url).rstrip("/")
    headers = {"Origin": origin, "Referer": origin + "/credit-packages",
               "Sec-Fetch-Site": "same-origin", "Idempotency-Key": KEY}
    provider = Mock(name="payment_provider")
    provider.merchant_environment = "is2-test"
    provider.merchant_account_id = MERCHANT_ACCOUNT_ID
    provider.create_checkout.side_effect = lambda **terms: {
        "checkout_id": "checkout-" + terms["purchase_id"],
        "checkout_url": "https://payments.example.test/hosted/" + terms["purchase_id"],
        "merchant_environment": "is2-test",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    provider.allowed_checkout_origins = ("https://payments.example.test",)
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    _context(billing_client, ACCOUNT_ID, USER_ID)
    original_quote = _quote(billing_client, headers, ACCOUNT_ID)
    credits_before = _credits()
    original_payload = {"customer_account_id": ACCOUNT_ID,
                        "quote_id": original_quote["quote_id"]}
    original = billing_client.post("/credit-checkouts", headers=headers, json=original_payload)
    assert original.status_code == 201, original.text
    outcome = original.json()
    provider.create_checkout.assert_called_once_with(
        purchase_id=outcome["purchase_id"],
        **{field: original_quote[field] for field in (
            "customer_account_id", "quote_id", "package_id", "quantity",
            "price_cents", "currency", "catalog_version",
        )},
    )
    stored = billing_client.get(f"/credit-purchases/{outcome['purchase_id']}",
                                params={"customer_account_id": ACCOUNT_ID})
    assert stored.status_code == 200
    original_purchase = stored.json()
    assert original_purchase["accepted_quote"] == original_quote
    assert _credits() == credits_before

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": OTHER_IDENTITY})
    _context(billing_client, OTHER_ACCOUNT, OTHER_USER)
    own_quote = _quote(billing_client, headers, OTHER_ACCOUNT)
    calls_before = list(provider.mock_calls)
    before = _snapshot()
    # Possession of both the key and original quote ID grants no authority.
    denied = billing_client.post("/credit-checkouts", headers=headers, json={
        "customer_account_id": claimed_account, "quote_id": original_quote["quote_id"],
    })
    failures = []
    if denied.status_code != expected_status:
        failures.append(f"expected HTTP {expected_status}; got {denied.status_code}")
    exposed = denied.text + "\n" + "\n".join(denied.headers.values())
    for field in ("purchase_id", "checkout_id", "checkout_url", "quote_id"):
        if outcome[field] in exposed:
            failures.append(f"disclosed original {field}")
    if "location" in denied.headers:
        failures.append("returned a redirect destination")
    if provider.mock_calls != calls_before:
        failures.append("contacted payment provider")
    if _snapshot() != before:
        failures.append("changed stored state")
    if _credits() != credits_before:
        failures.append("changed credit balances or history")
    assert not failures, "IS-2R2S3: " + "; ".join(failures)

    # The same key in the other authorized account must not replay the
    # original account's purchase. It can create that account's own purchase.
    own_payload = {"customer_account_id": OTHER_ACCOUNT, "quote_id": own_quote["quote_id"]}
    own = billing_client.post("/credit-checkouts", headers=headers, json=own_payload)
    assert own.status_code == 201, own.text
    assert own.json()["customer_account_id"] == OTHER_ACCOUNT
    assert own.json()["quote_id"] == own_quote["quote_id"]
    for field in ("purchase_id", "checkout_id", "checkout_url"):
        assert own.json()[field] != outcome[field]
    assert provider.create_checkout.call_count == 2
    assert len(provider.mock_calls) == 2
    assert provider.create_checkout.call_args.kwargs == {
        "purchase_id": own.json()["purchase_id"],
        **{field: own_quote[field] for field in (
            "customer_account_id", "quote_id", "package_id", "quantity",
            "price_cents", "currency", "catalog_version",
        )},
    }
    calls_after = list(provider.mock_calls)
    after = _snapshot()
    replay = billing_client.post("/credit-checkouts", headers=headers, json=own_payload)
    assert replay.status_code == 201
    assert replay.json() == own.json()

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": IDENTITY_ID})
    _context(billing_client, ACCOUNT_ID, USER_ID)
    replay = billing_client.post("/credit-checkouts", headers=headers, json=original_payload)
    assert replay.status_code == 201
    assert replay.json() == outcome
    stored = billing_client.get(f"/credit-purchases/{outcome['purchase_id']}",
                                params={"customer_account_id": ACCOUNT_ID})
    assert stored.status_code == 200
    assert stored.json() == original_purchase
    assert provider.mock_calls == calls_after
    assert _credits() == credits_before
    assert _snapshot() == after
