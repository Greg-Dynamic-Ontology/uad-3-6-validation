"""IS-3R3S3: an older non-capture event cannot undo a committed capture.

Scenario (features/information-security/IS-3-...feature, @IS-3R3S3):
  Given captured payment and its credit issuance are committed
  When an older authenticated pending event arrives
  Then the event does not undo confirmed capture or repeat issuance
  And refunds and reversals require their own verified financial events

References IT-67R3S6 (older pending acknowledged without changing confirmed
state), IS-3R2S1 (explicit merchant identity) and ADR-0023.

Reading of the last Then: a pending event, or any other verified event that
is not a refund or reversal (authorized, declined, canceled), must not act as
a refund or reversal. Each such event is older than the capture
(occurred_at earlier), authenticated, and otherwise matches the purchase.

Expected results (stated here, not taken from the code's output):
  * First verified capture of payment P: HTTP 200, status paid, balance
    7 -> 107 (uad-credits-100).
  * Each older authenticated event for P is acknowledged with HTTP 200, the
    IT-67R3S6 contract for an obsolete pending notification.
  * After it: credit_purchases, credit_purchase_quotes, cv_credit_lots,
    cv_credit_history, payment_credit_issuances and
    payment_reconciliation_cases are identical to the state right after the
    capture; balance stays 107; exactly one issuance links P to the
    purchase; the purchase stays paid with P, keeps its confirmed_at, and its
    receipt still names P.

Decisions deliberately left open: what a verified refund or reversal event
does (how many credits it removes, whether spent credits can be clawed back,
and its response). No refund behavior is asserted here.

All data is temporary. Only external identity and the provider verification
boundary are substituted.
"""

import json
from contextlib import closing
import sqlite3

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


MERCHANT_ACCOUNT_ID = "is3-r3s3-provider-merchant"
MERCHANT_ENVIRONMENT = "sandbox"
SIGNATURE = "synthetic-verified-r3s3"
PAYMENT_ID = "captured-payment-r3s3"


class OrderedEventProvider:
    merchant_environment = MERCHANT_ENVIRONMENT
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = ("https://payments.example.test",)

    def __init__(self):
        self.calls = []

    def create_checkout(self, **terms):
        return {
            "checkout_id": "checkout-r3s3",
            "checkout_url": "https://payments.example.test/checkout/r3s3",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    def verify_notification(self, *, raw_body, signature):
        assert signature == SIGNATURE
        self.calls.append(raw_body)
        return json.loads(raw_body)


def _notify(client, event):
    return client.post("/payment-notifications", content=json.dumps(event), headers={
        "Content-Type": "application/json",
        "Payment-Signature": SIGNATURE,
    })


def _snapshot():
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        return {
            name: (db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                   if name in tables else [])
            for name in ("credit_purchases", "credit_purchase_quotes",
                         "cv_credit_lots", "cv_credit_history",
                         "payment_credit_issuances", "payment_reconciliation_cases")
        }


@pytest.mark.parametrize("older_status", ["pending", "authorized", "declined", "canceled"])
def test_is_3_r3_s3_preserve_confirmed_capture_against_older_pending_event(
    billing_client, monkeypatch, older_status,
):
    from app.api import customer_validation_entry as entry

    provider = OrderedEventProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r3s3-lot", ACCOUNT_ID, "prior-payment", 7))
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert selected.status_code == 201, "SETUP: create the quote."
    accepted = billing_client.post(
        f"/credit-quotes/{selected.json()['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200, "SETUP: accept the quote."
    quote = accepted.json()
    started = billing_client.post("/credit-checkouts",
        headers={"Idempotency-Key": "r3s3-purchase"},
        json={"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]})
    assert started.status_code == 201, "SETUP: start one checkout."
    checkout = started.json()
    purchase_id = checkout["purchase_id"]
    url = f"/credit-purchases/{purchase_id}"
    account = {"customer_account_id": ACCOUNT_ID}
    capture = {
        "event_id": "capture-r3s3",
        "payment_id": PAYMENT_ID,
        "status": "captured",
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": MERCHANT_ENVIRONMENT,
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
        "occurred_at": "2026-01-02T12:00:00+00:00",
    }

    # Given captured payment and its credit issuance are committed.
    first = _notify(billing_client, capture)
    assert first.status_code == 200, "SETUP: the capture must issue credits."
    assert first.json()["status"] == "paid"
    assert CycleStore().available_credits(ACCOUNT_ID) == 107
    committed = _snapshot()
    paid = billing_client.get(url, params=account).json()
    assert paid["status"] == "paid" and paid["payment_id"] == PAYMENT_ID
    assert paid.get("confirmed_at"), "SETUP: capture must record its confirmation time."

    # When an older authenticated non-capture event arrives.
    older = dict(capture, event_id=f"older-{older_status}-r3s3", status=older_status,
                 occurred_at="2026-01-02T11:00:00+00:00")
    response = _notify(billing_client, older)
    assert len(provider.calls) == 2, "The older event must pass provider verification."
    assert response.status_code == 200, (
        f"IS-3R3S3: acknowledge the obsolete {older_status} event without "
        f"changing confirmed state; got HTTP {response.status_code}."
    )

    # Then the event does not undo confirmed capture or repeat issuance.
    assert _snapshot() == committed, (
        f"An older {older_status} event must not undo capture, act as a refund "
        "or reversal, add or remove credit lots, add history, or open a case."
    )
    assert CycleStore().available_credits(ACCOUNT_ID) == 107
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        issuances = db.execute(
            "SELECT merchant_environment, payment_id, purchase_id "
            "FROM payment_credit_issuances").fetchall()
    assert issuances == [(MERCHANT_ENVIRONMENT, PAYMENT_ID, purchase_id)]
    still_paid = billing_client.get(url, params=account)
    assert still_paid.status_code == 200
    assert still_paid.json() == paid
    receipt = billing_client.get(url + "/receipt", params=account)
    assert receipt.status_code == 200
    assert f'data-testid="receipt-payment-id">{PAYMENT_ID}<' in receipt.text
