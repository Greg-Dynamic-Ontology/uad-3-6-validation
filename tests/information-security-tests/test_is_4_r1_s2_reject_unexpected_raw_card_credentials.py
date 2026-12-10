"""IS-4R1S2: raw card credentials sent to UAD are rejected and not retained.

Scenario (features/information-security/IS-4-...feature, @IS-4R1S2):
  Given a caller sends raw card credentials to a UAD purchase endpoint
  When UAD processes the request
  Then those credentials are not accepted as purchase inputs
  And they are not persisted in application records or logs
  And they are not echoed in the response

References IS-4R1S1 (card entry stays on the provider surface), IT-67R1S3
and IS-2R2S2 (unexpected purchase inputs are rejected with HTTP 422),
IS-3R2S1 (explicit merchant identity), IT-78 and ADR-0023.

UAD purchase endpoints in scope: POST /credit-quotes,
POST /credit-quotes/{quote_id}/accept, POST /credit-checkouts and
POST /credit-purchases/{purchase_id}/reconcile. Each request is otherwise
valid and same-origin, from the authorized billing administrator; it adds
raw card fields at the top level of the JSON body. The card number is a
payment provider's published test card number; the security code and
cardholder name are synthetic. None is a real credential.

Expected results (stated here, not taken from the code's output):
  * HTTP 422 (the established status for unexpected purchase inputs).
  * The response body contains neither the card number, the security code
    nor the cardholder name.
  * The customer store is byte-for-byte unchanged (full SQL dump), and the
    provider is not asked to create a checkout or verify a payment.
  * No log record captured at DEBUG level or above, from any logger,
    contains the card number, the security code or the cardholder name.

Decisions deliberately left open: card data nested deeper in a body, card
data in query strings or headers, and the payment-notification endpoint,
which receives provider (not customer) messages.

All data is temporary. Only external identity and the provider are
substituted.
"""

import json
import logging
import re
import sqlite3

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


MERCHANT_ACCOUNT_ID = "is4-r1s2-provider-merchant"
# A payment provider's published test card number and synthetic values.
RAW_CARD_NUMBER = "4242424242424242"
RAW_SECURITY_CODE = "7319"
RAW_CARDHOLDER = "IS4 R1S2 Synthetic Cardholder"
RAW_CARD_FIELDS = {
    "card_number": RAW_CARD_NUMBER,
    "card_security_code": RAW_SECURITY_CODE,
    "card_expiry": "12/34",
    "cardholder_name": RAW_CARDHOLDER,
}


class RecordingProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = ("https://payments.example.test",)

    def __init__(self):
        self.checkouts = []
        self.payment_checks = []

    def create_checkout(self, **terms):
        self.checkouts.append(terms)
        return {
            "checkout_id": f"checkout-is4-r1s2-{len(self.checkouts)}",
            "checkout_url": f"https://payments.example.test/checkout/is4-r1s2-{len(self.checkouts)}",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
        }

    def verify_payment(self, *, checkout_id):
        self.payment_checks.append(checkout_id)
        raise AssertionError("Raw card input reached provider payment verification.")


def _dump():
    path = CustomerValidationStore().path.resolve()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        return tuple(db.iterdump())


def _contains_card_secret(text):
    return (RAW_CARD_NUMBER in text or RAW_CARDHOLDER in text
            or re.search(rf"(?<![0-9A-Za-z]){RAW_SECURITY_CODE}(?![0-9A-Za-z])", text))


@pytest.mark.parametrize("endpoint", ["quote", "accept", "checkout", "reconcile"])
def test_is_4_r1_s2_reject_unexpected_raw_card_credentials(
    billing_client, monkeypatch, caplog, endpoint,
):
    from app.api import customer_validation_entry as entry

    provider = RecordingProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    origin = str(billing_client.base_url).rstrip("/")
    headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}

    # Prepare the state each endpoint needs, using the normal purchase path.
    quote = billing_client.post("/credit-quotes", headers=headers, json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert quote.status_code == 201, "SETUP: create the quote."
    quote_id = quote.json()["quote_id"]
    if endpoint in {"checkout", "reconcile"}:
        accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept",
                                       headers=headers, json=account)
        assert accepted.status_code == 200, "SETUP: accept the quote."
    purchase_id = None
    if endpoint == "reconcile":
        started = billing_client.post("/credit-checkouts",
            headers=dict(headers, **{"Idempotency-Key": "is4-r1s2-setup"}),
            json={"customer_account_id": ACCOUNT_ID, "quote_id": quote_id})
        assert started.status_code == 201, "SETUP: start one checkout."
        purchase_id = started.json()["purchase_id"]
    checkouts_before = len(provider.checkouts)

    requests = {
        "quote": ("/credit-quotes",
                  {"customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100"}),
        "accept": (f"/credit-quotes/{quote_id}/accept", dict(account)),
        "checkout": ("/credit-checkouts",
                     {"customer_account_id": ACCOUNT_ID, "quote_id": quote_id}),
        "reconcile": (f"/credit-purchases/{purchase_id}/reconcile", dict(account)),
    }
    path, body = requests[endpoint]
    body.update(RAW_CARD_FIELDS)
    before = _dump()
    caplog.clear()
    caplog.set_level(logging.DEBUG)

    # Given a caller sends raw card credentials to a UAD purchase endpoint.
    response = billing_client.post(path, content=json.dumps(body), headers=dict(
        headers, **{"Content-Type": "application/json",
                    "Idempotency-Key": f"is4-r1s2-{endpoint}"}))

    # Then those credentials are not accepted as purchase inputs.
    assert response.status_code == 422, (
        f"IS-4R1S2: {path} must reject raw card fields as purchase inputs; "
        f"got HTTP {response.status_code}."
    )
    assert len(provider.checkouts) == checkouts_before, "No checkout may be created."
    assert provider.payment_checks == [], "No provider payment check may be made."
    # And they are not persisted in application records or logs.
    assert _dump() == before, "A rejected request must not change stored records."
    logged = [record.getMessage() + " " + json.dumps(record.__dict__, default=str)
              for record in caplog.records]
    assert not [line for line in logged if _contains_card_secret(line)], (
        "Raw card credentials must not appear in any log record."
    )
    # And they are not echoed in the response.
    # Evaluate first so the failure report itself does not repeat the values.
    echoed = bool(_contains_card_secret(response.text))
    masked = (response.text.replace(RAW_CARD_NUMBER, "<card number>")
              .replace(RAW_CARDHOLDER, "<cardholder>")
              .replace(f'"{RAW_SECURITY_CODE}"', '"<security code>"'))
    assert not echoed, (
        "IS-4R1S2: the rejection must not echo raw card credentials; got "
        + masked[:400]
    )
