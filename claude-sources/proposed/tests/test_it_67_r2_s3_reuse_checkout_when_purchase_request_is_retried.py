"""IT-67R2S3: account-scoped checkout idempotency.

Contract: POST /credit-checkouts accepts the Idempotency-Key header.
An identical account/quote/key retry returns the original checkout outcome
(200 or 201), without another provider call or purchase record. Reusing that
account/key with a different accepted quote returns 409. Another authorized
account can independently use the same key.

Real application routing and temporary SQLite storage; only external identity
and the provider are substitutes. No live payment or credits are needed.
This covers completed sequential retries, not concurrent/in-flight recovery.
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r2s3-merchant"


class RecordingProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    def __init__(self):
        self.calls = []

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        self.calls.append(dict(terms))
        number = len(self.calls)
        return {"checkout_id": f"provider-checkout-{number}",
                "checkout_url": f"https://payments.example.test/checkout/{number}",
                "merchant_environment": self.merchant_environment,
                "merchant_account_id": self.merchant_account_id}


@pytest.fixture
def provider(monkeypatch):
    from app.api import customer_validation_entry as entry
    recorder = RecordingProvider()
    monkeypatch.setattr(entry, "_checkout_provider", recorder)
    return recorder


def _accepted_quote(client, account=ACCOUNT_ID, package="uad-credits-500"):
    response = client.post("/credit-quotes", json={
        "customer_account_id": account, "package_id": package,
    })
    assert response.status_code == 201, "SETUP: quote creation must work."
    quote = response.json()
    response = client.post(f"/credit-quotes/{quote['quote_id']}/accept", json={
        "customer_account_id": account,
    })
    assert response.status_code == 200, "SETUP: quote acceptance must work."
    assert response.json()["status"] == "accepted"
    return response.json()


def _checkout(client, quote, key):
    return client.post("/credit-checkouts", headers={"Idempotency-Key": key}, json={
        "customer_account_id": quote["customer_account_id"],
        "quote_id": quote["quote_id"],
    })


def _snapshot():
    with sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True) as db:
        return tuple(db.iterdump())


def _purchases(account):
    with sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True) as db:
        return db.execute(
            "SELECT purchase_id FROM credit_purchases WHERE customer_account_id=? ORDER BY purchase_id",
            (account,),
        ).fetchall()


def test_it_67_r2_s3_reuse_checkout_for_identical_retry(billing_client, provider):
    quote = _accepted_quote(billing_client)
    key = "it67-r2-s3-identical"
    first = _checkout(billing_client, quote, key)
    assert first.status_code == 201
    original = first.json()
    assert original["purchase_id"]
    assert len(provider.calls) == 1
    before = _snapshot()
    assert _purchases(ACCOUNT_ID) == [(original["purchase_id"],)]

    # New HTTP clients ensure reuse is not dependent on a client connection.
    for _ in range(2):
        with TestClient(billing_client.app, follow_redirects=False) as retry_client:
            retry = _checkout(retry_client, quote, key)
        assert retry.status_code in {200, 201}
        assert retry.json() == original, (
            "IT-67R2S3: the same account, request and idempotency key must "
            "return the existing purchase and checkout outcome."
        )
        assert len(provider.calls) == 1, "A retry must not create another provider checkout."
        assert _purchases(ACCOUNT_ID) == [(original["purchase_id"],)]
        assert _snapshot() == before, "Retry must not create another obligation or change credits."


def test_it_67_r2_s3_reject_key_reuse_with_changed_terms(billing_client, provider):
    original_quote = _accepted_quote(billing_client, package="uad-credits-500")
    changed_quote = _accepted_quote(billing_client, package="uad-credits-1000")
    assert original_quote["price_cents"] != changed_quote["price_cents"]
    key = "it67-r2-s3-conflict"
    first = _checkout(billing_client, original_quote, key)
    assert first.status_code == 201
    original = first.json()
    before = _snapshot()
    conflict = _checkout(billing_client, changed_quote, key)
    assert conflict.status_code == 409, (
        "IT-67R2S3: reusing an account's idempotency key for different "
        f"purchase terms must return HTTP 409; got {conflict.status_code}."
    )
    assert len(provider.calls) == 1, "Conflicting terms must not reach the provider."
    assert _snapshot() == before, "A conflict must leave the recorded purchase and ledger unchanged."
    retry = _checkout(billing_client, original_quote, key)
    assert retry.status_code in {200, 201}
    assert retry.json() == original, "A rejected conflict must not replace the original outcome."
    assert len(provider.calls) == 1
    assert _snapshot() == before


def test_it_67_r2_s3_scope_keys_to_customer_account(billing_client, provider):
    other_account = "it67-r2-s3-other-account"
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                   (other_account, "Second authorized account", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (other_account, USER_ID, "billing administrator", 1))
    first_quote = _accepted_quote(billing_client)
    other_quote = _accepted_quote(billing_client, account=other_account)
    key = "same-key-independent-accounts"
    first = _checkout(billing_client, first_quote, key)
    second = _checkout(billing_client, other_quote, key)
    assert first.status_code == second.status_code == 201
    a, b = first.json(), second.json()
    assert a["customer_account_id"] == ACCOUNT_ID
    assert b["customer_account_id"] == other_account
    assert a["purchase_id"] != b["purchase_id"]
    assert a["checkout_id"] != b["checkout_id"]
    assert len(provider.calls) == 2
    assert _purchases(ACCOUNT_ID) == [(a["purchase_id"],)]
    assert _purchases(other_account) == [(b["purchase_id"],)]
