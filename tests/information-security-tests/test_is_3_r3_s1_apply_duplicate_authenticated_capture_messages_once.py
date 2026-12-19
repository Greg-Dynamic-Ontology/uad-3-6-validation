"""IS-3R3S1: duplicate authenticated captures are applied once.

Scenario (features/information-security/IS-3-...feature, @IS-3R3S1):
  Given captured payment has already issued its credits
  When authenticated duplicate messages arrive sequentially or concurrently
  Then there remains exactly one issuance for that payment
  And different notification identifiers do not bypass duplicate protection
  And the account balance is not increased again

References IT-67R3S6 (one issuance per payment), IS-3R2S1 (explicit merchant
identity on provider, checkout result and verified event) and ADR-0023.
Unlike IT-67R3S6, the Given is a capture that has ALREADY issued its credits;
the duplicates arrive afterwards, one after another or all at once.

Expected results (stated here, not taken from the code's output):
  * First verified capture of payment P: HTTP 200, status paid, balance
    7 -> 107 (uad-credits-100).
  * Each authenticated duplicate of P, including an exact replay and messages
    with different event_id values, is acknowledged with the IT-67R3S6
    retry contract: HTTP 200 {status: paid, purchase_id, payment_id: P}.
  * After the duplicates: exactly one payment_credit_issuances row for P,
    linked to the purchase; credit_purchases, credit_purchase_quotes,
    cv_credit_lots, cv_credit_history and payment_credit_issuances are
    identical to the state right after the first capture; balance stays 107.
  * Duplicates are never held as reconciliation cases (no new
    payment_reconciliation_cases rows), because they agree with the purchase.

Decisions deliberately left open: the replay window and freshness rules
(IS-3R3S2) and the selected provider's signature format.

All data is temporary. Only external identity and the provider verification
boundary are substituted. Concurrent requests each use their own TestClient;
a bounded barrier at the verification boundary releases them together. This
exercises overlapping application requests, not multiple server processes.
"""

from concurrent.futures import ThreadPoolExecutor
import json
from contextlib import closing
import sqlite3
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


MERCHANT_ACCOUNT_ID = "is3-r3s1-provider-merchant"
MERCHANT_ENVIRONMENT = "sandbox"
SIGNATURE = "synthetic-verified-r3s1"
PAYMENT_ID = "captured-payment-r3s1"


class DuplicateCaptureProvider:
    merchant_environment = MERCHANT_ENVIRONMENT
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = ("https://payments.example.test",)

    def __init__(self):
        self.barrier = None
        self.calls = []

    def create_checkout(self, **terms):
        return {
            "checkout_id": "checkout-r3s1",
            "checkout_url": "https://payments.example.test/checkout/r3s1",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    def verify_notification(self, *, raw_body, signature):
        assert signature == SIGNATURE
        self.calls.append(raw_body)
        event = json.loads(raw_body)
        if self.barrier is not None:
            self.barrier.wait(timeout=15)
        return event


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


@pytest.mark.parametrize("arrival", ["sequential", "concurrent"])
def test_is_3_r3_s1_apply_duplicate_authenticated_capture_messages_once(
    billing_client, monkeypatch, arrival,
):
    from app import main
    from app.api import customer_validation_entry as entry

    provider = DuplicateCaptureProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r3s1-lot", ACCOUNT_ID, "prior-payment", 7))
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
        headers={"Idempotency-Key": "r3s1-purchase"},
        json={"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]})
    assert started.status_code == 201, "SETUP: start one checkout."
    checkout = started.json()
    purchase_id = checkout["purchase_id"]
    capture = {
        "event_id": "capture-r3s1-original",
        "payment_id": PAYMENT_ID,
        "status": "captured",
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": MERCHANT_ENVIRONMENT,
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }

    # Given captured payment has already issued its credits.
    first = _notify(billing_client, capture)
    assert first.status_code == 200, "SETUP: the first verified capture must issue credits."
    assert first.json()["status"] == "paid"
    assert CycleStore().available_credits(ACCOUNT_ID) == 107
    issued = _snapshot()
    assert len(issued["payment_credit_issuances"]) == 1, "SETUP: one issuance for P."

    # When authenticated duplicates arrive: an exact replay plus messages that
    # carry different notification identifiers for the same payment.
    duplicates = [capture] + [
        dict(capture, event_id=f"capture-r3s1-duplicate-{i}") for i in range(1, 5)
    ]
    if arrival == "concurrent":
        provider.barrier = Barrier(len(duplicates))

        def send(event):
            with TestClient(main.app, follow_redirects=False) as client:
                return _notify(client, event)

        with ThreadPoolExecutor(max_workers=len(duplicates)) as pool:
            responses = list(pool.map(send, duplicates))
        provider.barrier = None
    else:
        responses = [_notify(billing_client, event) for event in duplicates]

    assert len(provider.calls) == 1 + len(duplicates), (
        "Every duplicate must pass provider verification before it is applied."
    )
    assert [r.status_code for r in responses] == [200] * len(duplicates), (
        "IS-3R3S1: acknowledge authenticated duplicates without reissuing; got "
        f"HTTP {[r.status_code for r in responses]}."
    )
    for response in responses:
        assert response.json() == {
            "status": "paid", "purchase_id": purchase_id, "payment_id": PAYMENT_ID,
        }

    # Then there remains exactly one issuance for that payment.
    after = _snapshot()
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        issuances = db.execute(
            "SELECT merchant_environment, payment_id, purchase_id "
            "FROM payment_credit_issuances WHERE payment_id=?", (PAYMENT_ID,),
        ).fetchall()
    assert issuances == [(MERCHANT_ENVIRONMENT, PAYMENT_ID, purchase_id)]
    # And different notification identifiers do not bypass duplicate protection.
    assert after == issued, (
        "Duplicates with new event_id values must not add a credit lot, issuance "
        "history, payment issuance or reconciliation case, or rewrite the purchase."
    )
    # And the account balance is not increased again.
    assert CycleStore().available_credits(ACCOUNT_ID) == 107
    purchase = billing_client.get(f"/credit-purchases/{purchase_id}",
                                  params={"customer_account_id": ACCOUNT_ID})
    assert purchase.status_code == 200
    assert purchase.json()["status"] == "paid"
    assert purchase.json()["payment_id"] == PAYMENT_ID
    assert purchase.json()["accepted_quote"] == quote
