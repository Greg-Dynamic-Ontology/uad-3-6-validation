"""IS-3R2S1: retain inconsistent verified captures for reconciliation.

New merchant-identity contract: provider.merchant_account_id and the checkout
result identify the server-configured merchant. The purchase retains that
identity; normalized verified evidence retains merchant_account_id and is
compared with the recorded merchant. This is not customer_account_id.

References IT-67R3S5, IT-78, and IS-3R2S1. Existing files are unchanged.

Proposed provider contract: verify_notification(raw_body, signature) returns a
normalized, origin-verified event. The provider's merchant_environment and
checkout result identify the configured environment (sandbox in this test).

Proposed response: 202 {status: held_for_reconciliation, reconciliation_id}.
The acknowledgement follows a durable payment_reconciliation_cases record:
reconciliation_id, document (JSON). Document includes status, event_id,
payment_id, checkout_id, recorded_purchase_id, reported_purchase_id,
verified_payment, discrepancies, and recorded_at. Each discrepancy identifies
field, expected and actual. A hold is not a payment-success acknowledgement.

All data is temporary. Only external identity and provider are substituted.
No actual payment, signature cryptography, or financial-review UI is tested.
"""

from copy import deepcopy
from datetime import datetime
import json
from contextlib import closing
import sqlite3

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


class VerifiedCaptureProvider:
    merchant_environment = "sandbox"
    merchant_account_id = "is3-approved-provider-merchant"

    def __init__(self):
        self.calls = []
        self.event = None

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        return {"checkout_id": "checkout-r3s5",
                "checkout_url": "https://payments.example.test/checkout/r3s5",
                "merchant_environment": self.merchant_environment,
                "merchant_account_id": self.merchant_account_id}

    def verify_notification(self, *, raw_body, signature):
        assert signature == "synthetic-verified-signature"
        self.calls.append((raw_body, signature))
        return deepcopy(self.event)


def _financial_snapshot():
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        return {table: db.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
                for table in ("credit_purchases", "credit_purchase_quotes",
                              "cv_credit_lots", "cv_credit_history")}


@pytest.mark.parametrize("field,wrong", [
    ("amount_cents", 209999),
    ("currency", "EUR"),
    ("purchase_id", "unknown-purchase-reference"),
    ("merchant_environment", "production"),
    ("merchant_account_id", "different-provider-merchant"),
], ids=["amount-mismatch", "currency-mismatch", "purchase-reference-mismatch", "environment-mismatch", "merchant-account-mismatch"])
def test_is_3_r2_s1_prevent_issuance_from_mismatched_payment_evidence(
    billing_client, monkeypatch, field, wrong,
):
    from app.api import customer_validation_entry as entry

    provider = VerifiedCaptureProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r3s5-lot", ACCOUNT_ID, "prior-payment", 7))
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500",
    })
    assert selected.status_code == 201
    quote = selected.json()
    accepted = billing_client.post(f"/credit-quotes/{quote['quote_id']}/accept", json={
        "customer_account_id": ACCOUNT_ID,
    })
    assert accepted.status_code == 200
    accepted_quote = accepted.json()
    assert accepted_quote["status"] == "accepted"
    started = billing_client.post("/credit-checkouts", headers={
        "Idempotency-Key": "r3s5-setup",
    }, json={"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]})
    assert started.status_code == 201
    checkout = started.json()
    purchase_id = checkout["purchase_id"]
    payment = {
        "event_id": "verified-event-r3s5",
        "payment_id": "captured-payment-r3s5",
        "status": "captured",
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": provider.merchant_account_id,
    }
    expected = payment[field]
    payment[field] = wrong
    provider.event = deepcopy(payment)
    raw = json.dumps(payment).encode("utf-8")
    before = _financial_snapshot()
    assert CycleStore().available_credits(ACCOUNT_ID) == 7

    response = billing_client.post("/payment-notifications", content=raw, headers={
        "Content-Type": "application/json",
        "Payment-Signature": "synthetic-verified-signature",
    })
    assert provider.calls == [(raw, "synthetic-verified-signature")], (
        "Verify provider origin before reconciling payment facts."
    )
    assert response.status_code == 202, (
        "IS-3R2S1: retain the inconsistent verified capture for financial "
        f"review and acknowledge the hold; got HTTP {response.status_code}."
    )
    assert CycleStore().available_credits(ACCOUNT_ID) == 7
    outcome = response.json()
    assert outcome["status"] == "held_for_reconciliation"
    reconciliation_id = outcome["reconciliation_id"]
    assert isinstance(reconciliation_id, str) and reconciliation_id.strip()
    assert _financial_snapshot() == before, (
        "The inconsistent capture must not pay the purchase, rewrite its quote, "
        "or issue/change credits. Retain the discrepancy separately."
    )
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='payment_reconciliation_cases'").fetchone()
        assert table, "A log message alone does not retain a financial review case."
        rows = db.execute("SELECT document FROM payment_reconciliation_cases WHERE reconciliation_id=?",
                          (reconciliation_id,)).fetchall()
    assert len(rows) == 1
    case = json.loads(rows[0][0])
    assert case["reconciliation_id"] == reconciliation_id
    assert case["status"] == "held_for_reconciliation"
    assert case["event_id"] == payment["event_id"]
    assert case["payment_id"] == payment["payment_id"]
    assert case["checkout_id"] == checkout["checkout_id"]
    # Resolve the known checkout independently of the mismatched reference.
    assert case["recorded_purchase_id"] == purchase_id
    assert case["reported_purchase_id"] == payment["purchase_id"]
    assert case["verified_payment"] == payment
    assert case["discrepancies"] == [{"field": field, "expected": expected, "actual": wrong}]
    assert datetime.fromisoformat(case["recorded_at"].replace("Z", "+00:00")).tzinfo is not None

    stored_quote = billing_client.get(
        f"/credit-quotes/{quote['quote_id']}", params={"customer_account_id": ACCOUNT_ID},
    )
    assert stored_quote.status_code == 200
    assert stored_quote.json() == accepted_quote
    purchase = billing_client.get(
        f"/credit-purchases/{purchase_id}", params={"customer_account_id": ACCOUNT_ID},
    )
    assert purchase.status_code == 200
    assert purchase.json()["status"] == "pending"
    assert purchase.json()["accepted_quote"] == accepted_quote
    assert purchase.json()["merchant_account_id"] == provider.merchant_account_id, (
        "Bind the purchase to the configured provider merchant, not the notification's claim."
    )
    receipt = billing_client.get(
        f"/credit-purchases/{purchase_id}/receipt", params={"customer_account_id": ACCOUNT_ID},
    )
    assert receipt.status_code == 409

MERCHANT_ACCOUNT_ID = VerifiedCaptureProvider.merchant_account_id
