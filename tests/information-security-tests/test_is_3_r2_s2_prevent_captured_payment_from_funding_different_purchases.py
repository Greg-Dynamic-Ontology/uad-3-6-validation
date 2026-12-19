"""IS-3R2S2: a captured payment funds one recorded purchase only.

Scenario (features/information-security/IS-3-...feature, @IS-3R2S2):
  Given a provider payment has already funded a recorded purchase
  When another purchase attempts to claim that payment
  Then the service does not issue a second entitlement
  And the original payment-to-purchase relationship remains traceable

References IT-67R3S1, IT-67R3S5, IT-67R3S6, IS-3R2S1 and ADR-0023.
Follows the IS-3R2S1 merchant-identity pattern: the provider, each checkout
result and each verified event carry explicit merchant_account_id and
merchant_environment. Nothing relies on a default merchant.

Expected results (stated here, not taken from the code's output):
  * Purchase A is funded by captured payment P: HTTP 200, status paid,
    credits 7 -> 507.
  * A verified capture of P that claims purchase B (B's own checkout,
    amount, currency, merchant and environment all match B) does not pay B:
    HTTP 202 {status: held_for_reconciliation, reconciliation_id}, the
    IS-3R2S1 reconciliation contract (Rule IS-3R2).
  * No financial row changes: credit_purchases, credit_purchase_quotes,
    cv_credit_lots, cv_credit_history and payment_credit_issuances are
    identical before and after the claim. Balance stays 507.
  * Purchase B stays pending with no payment attached; its receipt is 409.
  * Traceability: purchase A stays paid with payment_id P and its receipt
    names P; exactly one issuance links P to A; the reconciliation case for
    the claim records P, B as the recorded and reported purchase, and a
    purchase_id discrepancy whose expected value is A (the purchase P funds)
    and whose actual value is B.

Decisions deliberately left open: cross-account claims, concurrent claims by
two purchases, and how a financial reviewer resolves the held case.

All data is temporary. Only external identity and the provider verification
boundary are substituted. No real payment or signature cryptography is used.
"""

from copy import deepcopy
from datetime import datetime
import json
from contextlib import closing
import sqlite3

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


MERCHANT_ACCOUNT_ID = "is3-r2s2-provider-merchant"
MERCHANT_ENVIRONMENT = "sandbox"
SIGNATURE = "synthetic-verified-r2s2"


class TwoCheckoutProvider:
    """Issues a distinct checkout per purchase; verification is substituted."""

    merchant_environment = MERCHANT_ENVIRONMENT
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = ("https://payments.example.test",)

    def __init__(self):
        self.created = 0
        self.calls = []
        self.event = None

    def create_checkout(self, **terms):
        self.created += 1
        suffix = f"r2s2-{self.created}"
        return {
            "checkout_id": f"checkout-{suffix}",
            "checkout_url": f"https://payments.example.test/checkout/{suffix}",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    def verify_notification(self, *, raw_body, signature):
        assert signature == SIGNATURE
        self.calls.append((raw_body, signature))
        return deepcopy(self.event)


def _financial_snapshot():
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        return {table: db.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
                for table in ("credit_purchases", "credit_purchase_quotes",
                              "cv_credit_lots", "cv_credit_history",
                              "payment_credit_issuances")}


def _start_purchase(client, package_id, idempotency_key):
    selected = client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": package_id,
    })
    assert selected.status_code == 201, "SETUP: quote must be offered."
    quote = selected.json()
    accepted = client.post(f"/credit-quotes/{quote['quote_id']}/accept", json={
        "customer_account_id": ACCOUNT_ID,
    })
    assert accepted.status_code == 200, "SETUP: quote must be accepted."
    started = client.post("/credit-checkouts", headers={
        "Idempotency-Key": idempotency_key,
    }, json={"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]})
    assert started.status_code == 201, "SETUP: checkout must start."
    return quote, accepted.json(), started.json()


def _capture_event(event_id, payment_id, quote, checkout):
    return {
        "event_id": event_id,
        "payment_id": payment_id,
        "status": "captured",
        "purchase_id": checkout["purchase_id"],
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": MERCHANT_ENVIRONMENT,
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }


def _notify(client, provider, event):
    provider.event = deepcopy(event)
    raw = json.dumps(event).encode("utf-8")
    response = client.post("/payment-notifications", content=raw, headers={
        "Content-Type": "application/json",
        "Payment-Signature": SIGNATURE,
    })
    assert provider.calls[-1] == (raw, SIGNATURE), (
        "Verify provider origin before reconciling payment facts."
    )
    return response


def test_is_3_r2_s2_prevent_captured_payment_from_funding_different_purchases(
    billing_client, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    provider = TwoCheckoutProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r2s2-lot", ACCOUNT_ID, "prior-payment", 7))

    quote_a, accepted_a, checkout_a = _start_purchase(
        billing_client, "uad-credits-500", "r2s2-purchase-a")
    quote_b, accepted_b, checkout_b = _start_purchase(
        billing_client, "uad-credits-100", "r2s2-purchase-b")
    purchase_a = checkout_a["purchase_id"]
    purchase_b = checkout_b["purchase_id"]
    assert purchase_a != purchase_b
    assert checkout_a["checkout_id"] != checkout_b["checkout_id"]

    # Given a provider payment has already funded a recorded purchase.
    payment_id = "captured-payment-r2s2"
    funded = _notify(billing_client, provider, _capture_event(
        "verified-event-r2s2-a", payment_id, quote_a, checkout_a))
    assert funded.status_code == 200, "SETUP: payment P must fund purchase A."
    assert funded.json()["status"] == "paid"
    assert CycleStore().available_credits(ACCOUNT_ID) == 507
    purchase_a_before = billing_client.get(
        f"/credit-purchases/{purchase_a}", params={"customer_account_id": ACCOUNT_ID},
    ).json()
    before = _financial_snapshot()

    # When another purchase attempts to claim that payment.
    claim = _capture_event("verified-event-r2s2-b", payment_id, quote_b, checkout_b)
    response = _notify(billing_client, provider, claim)

    # Then the service does not issue a second entitlement.
    assert response.status_code == 202, (
        "IS-3R2S2: a payment that already funded purchase A must not fund "
        f"purchase B; hold the claim for reconciliation. Got HTTP {response.status_code}."
    )
    outcome = response.json()
    assert outcome["status"] == "held_for_reconciliation"
    reconciliation_id = outcome["reconciliation_id"]
    assert isinstance(reconciliation_id, str) and reconciliation_id.strip()
    assert CycleStore().available_credits(ACCOUNT_ID) == 507
    assert _financial_snapshot() == before, (
        "The second claim must not pay purchase B, rewrite a quote, add a "
        "credit lot, add issuance history, or add a payment issuance."
    )
    purchase_b_after = billing_client.get(
        f"/credit-purchases/{purchase_b}", params={"customer_account_id": ACCOUNT_ID},
    )
    assert purchase_b_after.status_code == 200
    assert purchase_b_after.json()["status"] == "pending"
    assert purchase_b_after.json()["accepted_quote"] == accepted_b
    assert purchase_b_after.json().get("payment_id") is None, (
        "Purchase B must not be linked to a payment that funds purchase A."
    )
    receipt_b = billing_client.get(
        f"/credit-purchases/{purchase_b}/receipt", params={"customer_account_id": ACCOUNT_ID},
    )
    assert receipt_b.status_code == 409

    # And the original payment-to-purchase relationship remains traceable.
    purchase_a_after = billing_client.get(
        f"/credit-purchases/{purchase_a}", params={"customer_account_id": ACCOUNT_ID},
    )
    assert purchase_a_after.status_code == 200
    assert purchase_a_after.json() == purchase_a_before
    assert purchase_a_after.json()["status"] == "paid"
    assert purchase_a_after.json()["payment_id"] == payment_id
    assert purchase_a_after.json()["accepted_quote"] == accepted_a
    receipt_a = billing_client.get(
        f"/credit-purchases/{purchase_a}/receipt", params={"customer_account_id": ACCOUNT_ID},
    )
    assert receipt_a.status_code == 200
    assert f'data-testid="receipt-payment-id">{payment_id}<' in receipt_a.text

    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        issuances = db.execute(
            "SELECT merchant_environment, payment_id, purchase_id "
            "FROM payment_credit_issuances WHERE payment_id=?", (payment_id,),
        ).fetchall()
        rows = db.execute(
            "SELECT document FROM payment_reconciliation_cases WHERE reconciliation_id=?",
            (reconciliation_id,),
        ).fetchall()
    assert issuances == [(MERCHANT_ENVIRONMENT, payment_id, purchase_a)], (
        "Exactly one issuance links payment P to purchase A."
    )
    assert len(rows) == 1, "A log message alone does not retain a financial review case."
    case = json.loads(rows[0][0])
    assert case["reconciliation_id"] == reconciliation_id
    assert case["status"] == "held_for_reconciliation"
    assert case["event_id"] == claim["event_id"]
    assert case["payment_id"] == payment_id
    assert case["checkout_id"] == checkout_b["checkout_id"]
    assert case["recorded_purchase_id"] == purchase_b
    assert case["reported_purchase_id"] == purchase_b
    assert case["verified_payment"] == claim
    assert case["discrepancies"] == [
        {"field": "purchase_id", "expected": purchase_a, "actual": purchase_b},
    ], "The held claim must name the purchase that payment P already funds."
    assert datetime.fromisoformat(case["recorded_at"].replace("Z", "+00:00")).tzinfo is not None
