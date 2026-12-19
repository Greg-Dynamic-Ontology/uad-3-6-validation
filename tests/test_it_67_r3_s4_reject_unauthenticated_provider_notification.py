"""IT-67R3S4: reject notifications that fail provider-origin verification.

Proposed contract: POST /payment-notifications receives raw provider bytes
and a Payment-Signature header. _checkout_provider.verify_notification(
raw_body=..., signature=...) validates origin before payment processing and
raises ValueError on invalid signatures. Missing signatures are rejected too.
Both rejection cases return 401 or 403 and emit a WARNING review event with
extra fields event_type='payment_notification_rejected',
reason='provider_origin_unverified', and a server-generated diagnostic_id.

This is an application-boundary test with a rejecting provider substitute,
not a cryptographic signature test for any specific payment vendor. All
credentials and payment details below are deliberately synthetic sentinels.
Only a temporary database is used. No live payments or sign-in are needed.
"""

import json
import logging
from contextlib import closing
import sqlite3

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, billing_client,
)


SECRET = "synthetic-provider-secret-do-not-log-r3s4"
TOKEN = "synthetic-payment-token-do-not-log-r3s4"
SIGNATURE = "synthetic-invalid-signature-do-not-log-r3s4"


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r3s4-merchant"


class RejectingProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    def __init__(self):
        self.verifications = []
        self.payment_checks = []

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        return {"checkout_id": "checkout-r3s4",
                "checkout_url": "https://payments.example.test/checkout/r3s4",
                "merchant_environment": self.merchant_environment,
                "merchant_account_id": self.merchant_account_id}

    def verify_notification(self, *, raw_body, signature):
        self.verifications.append((raw_body, signature))
        # Deliberately include sensitive values to catch unsafe exception logging.
        raise ValueError(f"Verification failed: {SECRET} {TOKEN} {signature}")

    def verify_payment(self, **arguments):
        self.payment_checks.append(arguments)
        raise AssertionError("Unauthenticated notification reached payment processing.")


def _snapshot():
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.iterdump())


@pytest.mark.parametrize("signature", [None, SIGNATURE], ids=["missing-signature", "invalid-signature"])
def test_it_67_r3_s4_reject_unauthenticated_provider_notification(
    billing_client, monkeypatch, caplog, signature,
):
    from app.api import customer_validation_entry as entry

    provider = RejectingProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("existing-r3s4-lot", ACCOUNT_ID, "earlier-payment", 7))
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500",
    })
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json={
        "customer_account_id": ACCOUNT_ID,
    })
    assert accepted.status_code == 200
    checkout = billing_client.post("/credit-checkouts", headers={
        "Idempotency-Key": "r3s4-setup",
    }, json={"customer_account_id": ACCOUNT_ID, "quote_id": quote_id})
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]

    # An attacker supplies plausible captured-payment fields for a REAL pending
    # purchase. None may be trusted before authenticating the provider origin.
    raw = json.dumps({
        "event_id": "untrusted-event-r3s4",
        "type": "payment.captured",
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout.json()["checkout_id"],
        "payment_id": "forged-payment-r3s4",
        "amount_cents": 210000,
        "currency": "USD",
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
        "payment_token": TOKEN,
        "provider_secret": SECRET,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers["Payment-Signature"] = signature
    before = _snapshot()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        response = billing_client.post("/payment-notifications", content=raw, headers=headers)
    assert response.status_code in {401, 403}, (
        "IT-67R3S4: reject unauthenticated provider notifications with HTTP "
        f"401 or 403; got {response.status_code}."
    )
    if signature is not None:
        assert provider.verifications == [(raw, signature)], (
            "Verify the original bytes and signature through the provider adapter."
        )
    assert provider.payment_checks == []
    assert _snapshot() == before, "Rejection must not change financial or credit state."

    review = [r for r in caplog.records
              if getattr(r, "event_type", None) == "payment_notification_rejected"]
    assert len(review) == 1, "Record one structured rejection event for review."
    event = review[0]
    assert event.levelno >= logging.WARNING
    assert event.reason == "provider_origin_unverified"
    assert isinstance(event.diagnostic_id, str) and event.diagnostic_id.strip()
    assert event.diagnostic_id != "untrusted-event-r3s4"
    assert not event.exc_info, "Do not log provider exceptions containing payment secrets."
    # Inspect formatted logs AND structured fields, plus the response body.
    exposed = response.text + caplog.text + repr([r.__dict__ for r in caplog.records])
    for sensitive in (SECRET, TOKEN, SIGNATURE, raw.decode("utf-8")):
        assert sensitive not in exposed, "Rejection exposed payment secrets or raw notification data."
