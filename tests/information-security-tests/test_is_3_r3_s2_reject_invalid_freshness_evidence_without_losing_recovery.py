"""IS-3R3S2: a stale notification is rejected but recovery still works.

Scenario (features/information-security/IS-3-...feature, @IS-3R3S2):
  Given the selected provider contract requires freshness validation
  When a notification fails that validation
  Then that notification does not authorize a financial change
  And trusted reconciliation can still determine the actual payment outcome

References IT-67R3S4, IT-67R4S1, IS-3R1S1, IS-3R1S3, IS-3R2S1 and ADR-0023.
The feature file says signature format, key management and freshness checks
follow the selected provider's approved integration contract, and that no
replay-window duration is established. So freshness is judged inside the
provider adapter. The test-only adapter below authenticates the exact bytes
and then applies its own freshness rule; it raises ValueError when freshness
fails, which is the existing adapter contract for an unverifiable
notification (IT-67R3S4, IS-3R1S1). The window it uses is a test fixture
value, not a product policy, and no vendor is selected here.

Expected results (stated here, not taken from the code's output):
  * The stale notification carries authentic, otherwise matching capture facts
    for the purchase, so only freshness stands between it and issuance.
  * Notification: HTTP 401 with a diagnostic_id; the provider adapter saw the
    exact bytes; the independent payment query is NOT called; the whole
    customer store is byte-for-byte unchanged; balance stays 7; the purchase
    stays pending; its receipt is 409.
  * Trusted reconciliation (POST /credit-purchases/{id}/reconcile, same-origin
    billing administrator, provider verify_payment by checkout_id) then
    returns HTTP 200 {status: paid, purchase_id, payment_id}; balance becomes
    107 (uad-credits-100); exactly one issuance links the payment to the
    purchase; the purchase is paid and its receipt names the payment.

Decisions deliberately left open: the selected provider, its signature
format and its freshness window; whether a freshness rejection should be
logged with a reason distinct from other origin failures.

All data and credentials are temporary synthetic test values.
"""

import hashlib
import hmac
import json
from contextlib import closing
import sqlite3

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


MERCHANT_ACCOUNT_ID = "is3-r3s2-provider-merchant"
MERCHANT_ENVIRONMENT = "sandbox"
SECRET = "synthetic-is3-r3s2-signing-secret"
PAYMENT_ID = "captured-payment-r3s2"
# Test-fixture clock and window only. Not a product replay-window policy.
ADAPTER_NOW = 1_800_000_000
ADAPTER_WINDOW_SECONDS = 300
STALE_TIMESTAMP = ADAPTER_NOW - 3_600


class FreshnessCheckingProvider:
    """Test-only adapter: authenticate bytes and timestamp, then check freshness."""

    merchant_environment = MERCHANT_ENVIRONMENT
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = ("https://payments.example.test",)

    def __init__(self):
        self.verifications = []
        self.payment_checks = []
        self.payment = None

    def create_checkout(self, **terms):
        return {
            "checkout_id": "checkout-r3s2",
            "checkout_url": "https://payments.example.test/checkout/r3s2",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    @staticmethod
    def sign(raw_body, timestamp):
        message = str(timestamp).encode("ascii") + b"." + raw_body
        digest = hmac.new(SECRET.encode("utf-8"), message, hashlib.sha256).hexdigest()
        return f"t={timestamp},v1={digest}"

    def verify_notification(self, *, raw_body, signature):
        self.verifications.append((raw_body, signature))
        parts = dict(item.split("=", 1) for item in signature.split(","))
        timestamp = int(parts["t"])
        if not hmac.compare_digest(self.sign(raw_body, timestamp), signature):
            raise ValueError("Synthetic authentication failed.")
        if abs(ADAPTER_NOW - timestamp) > ADAPTER_WINDOW_SECONDS:
            raise ValueError("Synthetic freshness validation failed.")
        return json.loads(raw_body)

    def verify_payment(self, *, checkout_id):
        self.payment_checks.append(checkout_id)
        assert checkout_id == self.payment["checkout_id"]
        return dict(self.payment)


def _dump():
    path = CustomerValidationStore().path.resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        return tuple(db.iterdump())


def test_is_3_r3_s2_reject_invalid_freshness_evidence_without_losing_recovery(
    billing_client, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    provider = FreshnessCheckingProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r3s2-lot", ACCOUNT_ID, "prior-payment", 7))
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
        headers={"Idempotency-Key": "r3s2-purchase"},
        json={"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]})
    assert started.status_code == 201, "SETUP: start one checkout."
    checkout = started.json()
    purchase_id = checkout["purchase_id"]
    capture = {
        "event_id": "stale-capture-r3s2",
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
    provider.payment = dict(capture, event_id="provider-query-r3s2")
    url = f"/credit-purchases/{purchase_id}"
    account = {"customer_account_id": ACCOUNT_ID}
    pending = billing_client.get(url, params=account)
    assert pending.status_code == 200 and pending.json()["status"] == "pending"
    before = _dump()

    # When a notification fails freshness validation (authentic but stale).
    raw = json.dumps(capture).encode("utf-8")
    stale_signature = provider.sign(raw, STALE_TIMESTAMP)
    response = billing_client.post("/payment-notifications", content=raw, headers={
        "Content-Type": "application/json",
        "Payment-Signature": stale_signature,
    })

    # Then that notification does not authorize a financial change.
    assert provider.verifications == [(raw, stale_signature)], (
        "The adapter must judge freshness on the exact received bytes."
    )
    assert response.status_code == 401, (
        "IS-3R3S2: a notification that fails freshness validation must be "
        f"rejected; got HTTP {response.status_code}."
    )
    assert isinstance(response.json().get("diagnostic_id"), str)
    assert provider.payment_checks == [], (
        "A rejected notification must not drive payment processing."
    )
    assert _dump() == before, "A stale notification must not change any stored state."
    assert CycleStore().available_credits(ACCOUNT_ID) == 7
    assert billing_client.get(url, params=account).json() == pending.json()
    assert billing_client.get(url + "/receipt", params=account).status_code == 409

    # And trusted reconciliation can still determine the actual payment outcome.
    origin = str(billing_client.base_url).rstrip("/")
    recovered = billing_client.post(url + "/reconcile", headers={
        "Origin": origin, "Sec-Fetch-Site": "same-origin",
    }, json=account)
    assert provider.payment_checks == [checkout["checkout_id"]], (
        "Reconciliation must query the provider for the recorded checkout."
    )
    assert recovered.status_code == 200, (
        "IS-3R3S2: trusted reconciliation must still recover the captured "
        f"payment after a stale notification; got HTTP {recovered.status_code}."
    )
    assert recovered.json() == {
        "status": "paid", "purchase_id": purchase_id, "payment_id": PAYMENT_ID,
    }
    assert CycleStore().available_credits(ACCOUNT_ID) == 107
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        issuances = db.execute(
            "SELECT merchant_environment, payment_id, purchase_id "
            "FROM payment_credit_issuances").fetchall()
    assert issuances == [(MERCHANT_ENVIRONMENT, PAYMENT_ID, purchase_id)]
    paid = billing_client.get(url, params=account)
    assert paid.status_code == 200
    assert paid.json()["status"] == "paid"
    assert paid.json()["payment_id"] == PAYMENT_ID
    assert paid.json()["accepted_quote"] == quote
    receipt = billing_client.get(url + "/receipt", params=account)
    assert receipt.status_code == 200
    assert f'data-testid="receipt-payment-id">{PAYMENT_ID}<' in receipt.text
