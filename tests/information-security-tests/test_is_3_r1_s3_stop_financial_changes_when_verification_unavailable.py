"""IS-3R1S3: verification outages preserve a recoverable pending purchase.

References IT-67 and IS-3R1S3. Real routes, authorization, persistence and
issuance are exercised using the unchanged historical billing fixture.
Only external identity verification and the provider integration are replaced.
The test provider models notification authentication followed by an independent
payment query; it does not implement or certify vendor cryptography.
All credentials below are synthetic. No live sign-in or payments are needed.
"""

import json
import logging
from contextlib import closing
import sqlite3

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


SECRET = "synthetic-is3-r1-s3-signing-secret"
TOKEN = "synthetic-is3-r1-s3-provider-credential"
SIGNATURE = "synthetic-is3-r1-s3-authentication"


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is3-r1s3-merchant"


class OutageProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = ("https://payments.example.test",)

    def __init__(self, stage, exception_type):
        self.stage = stage
        self.exception_type = exception_type
        self.unavailable = True
        self.notifications = []
        self.payment_checks = []
        self.checkout_calls = []
        self.payment = None

    def create_checkout(self, **terms):
        self.checkout_calls.append(dict(terms))
        return {
            "checkout_id": "is3-r1-s3-checkout",
            "checkout_url": "https://payments.example.test/checkout/is3-r1-s3",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": MERCHANT_ACCOUNT_ID,
        }

    def _outage(self):
        raise self.exception_type(f"Provider unavailable: {SECRET} {TOKEN}")

    def verify_notification(self, *, raw_body, signature):
        self.notifications.append((raw_body, signature))
        if self.unavailable and self.stage == "notification-authentication":
            self._outage()
        if signature != SIGNATURE:
            raise ValueError("Invalid synthetic authentication")
        event = json.loads(raw_body)
        assert event["checkout_id"] == self.payment["checkout_id"]
        # A verified notification is still not a successful independent query.
        return self.verify_payment(checkout_id=event["checkout_id"])

    def verify_payment(self, *, checkout_id):
        self.payment_checks.append(checkout_id)
        assert checkout_id == self.payment["checkout_id"]
        if self.unavailable:
            self._outage()
        return dict(self.payment)


def _snapshot():
    path = CustomerValidationStore().path.resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        return tuple(db.iterdump())


def _credit_records():
    path = CustomerValidationStore().path.resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        return (
            tuple(db.execute("SELECT * FROM cv_credit_lots ORDER BY lot_id")),
            tuple(db.execute("SELECT * FROM cv_credit_history ORDER BY event_id")),
        )


@pytest.mark.parametrize("exception_type", [TimeoutError, ConnectionError],
                         ids=["timeout", "connection-unavailable"])
@pytest.mark.parametrize("stage", [
    "notification-authentication", "notification-payment-query", "reconciliation-payment-query",
])
def test_is_3_r1_s3_stop_financial_changes_when_verification_unavailable(
    billing_client, monkeypatch, caplog, stage, exception_type,
):
    from app.api import customer_validation_entry as entry

    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("is3-r1-s3-existing", ACCOUNT_ID, "earlier-payment", 17))
    provider = OutageProvider(stage, exception_type)
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    origin = str(billing_client.base_url).rstrip("/")
    headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}
    account = {"customer_account_id": ACCOUNT_ID}
    created = billing_client.post("/credit-quotes", headers=headers,
                                  json={**account, "package_id": "uad-credits-100"})
    assert created.status_code == 201, created.text
    accepted = billing_client.post(f"/credit-quotes/{created.json()['quote_id']}/accept",
                                   headers=headers, json=account)
    assert accepted.status_code == 200, accepted.text
    quote = accepted.json()
    assert quote["status"] == "accepted"
    checkout = billing_client.post("/credit-checkouts", headers=headers,
                                   json={**account, "quote_id": quote["quote_id"]})
    assert checkout.status_code == 201, checkout.text
    result = checkout.json()
    url = f"/credit-purchases/{result['purchase_id']}"
    pending = billing_client.get(url, params=account)
    assert pending.status_code == 200
    assert pending.json()["status"] == "pending"
    provider.payment = {
        "event_id": "is3-r1-s3-capture", "payment_id": "is3-r1-s3-payment",
        "status": "captured", "purchase_id": result["purchase_id"],
        "customer_account_id": ACCOUNT_ID, "checkout_id": result["checkout_id"],
        "amount_cents": quote["price_cents"], "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    raw = json.dumps({**provider.payment, "credential": TOKEN}).encode("utf-8")
    before = _snapshot()
    before_credits = _credit_records()
    assert CycleStore().available_credits(ACCOUNT_ID) == 17

    # Repeated unverified captured claims must remain harmless and retryable.
    for attempt in range(1, 3):
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            if stage == "reconciliation-payment-query":
                response = billing_client.post(url + "/reconcile", headers=headers, json=account)
            else:
                response = billing_client.post("/payment-notifications", content=raw, headers={
                    "Content-Type": "application/json", "Payment-Signature": SIGNATURE,
                })
        assert response.status_code == 503, (
            "IS-3R1S3: verification outage must remain retryable, not acknowledged as capture "
            f"or misclassified as invalid authentication; got {response.status_code}."
        )
        assert "location" not in response.headers
        assert _snapshot() == before, "Unavailable verification changed durable state."
        assert _credit_records() == before_credits
        assert CycleStore().available_credits(ACCOUNT_ID) == 17
        retained = billing_client.get(url, params=account)
        assert retained.status_code == 200
        assert retained.json() == pending.json(), "Retain the original recoverable purchase."
        receipt = billing_client.get(url + "/receipt", params=account)
        assert receipt.status_code == 409
        if stage == "notification-authentication":
            assert provider.notifications == [(raw, SIGNATURE)] * attempt
            assert provider.payment_checks == []
        elif stage == "notification-payment-query":
            assert provider.notifications == [(raw, SIGNATURE)] * attempt
            assert provider.payment_checks == [result["checkout_id"]] * attempt
        else:
            assert provider.notifications == []
            assert provider.payment_checks == [result["checkout_id"]] * attempt
        exposed = response.text + caplog.text + repr([r.__dict__ for r in caplog.records])
        for sensitive in (SECRET, TOKEN, SIGNATURE, raw.decode("utf-8")):
            assert sensitive not in exposed

    # Demonstrate recoverability rather than merely asserting status=pending.
    provider.unavailable = False
    checks_before = len(provider.payment_checks)
    recovered = billing_client.post(url + "/reconcile", headers=headers, json=account)
    assert recovered.status_code == 200, recovered.text
    assert len(provider.payment_checks) == checks_before + 1
    assert provider.payment_checks[-1] == result["checkout_id"]
    assert CycleStore().available_credits(ACCOUNT_ID) == 17 + quote["quantity"]
    confirmed = billing_client.get(url, params=account)
    assert confirmed.status_code == 200
    assert confirmed.json()["accepted_quote"] == quote
    receipt = billing_client.get(url + "/receipt", params=account)
    assert receipt.status_code == 200
    issued = _credit_records()
    repeated = billing_client.post(url + "/reconcile", headers=headers, json=account)
    assert repeated.status_code == 200
    assert _credit_records() == issued, "Recovery retry must not issue credits twice."
    assert CycleStore().available_credits(ACCOUNT_ID) == 17 + quote["quantity"]
    assert len(provider.checkout_calls) == 1
