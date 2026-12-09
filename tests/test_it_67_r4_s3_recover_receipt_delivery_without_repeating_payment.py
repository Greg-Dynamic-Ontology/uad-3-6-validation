"""IT-67R4S3: retry in-app receipt delivery without repeating payment.

Receipt delivery means the authorized HTML receipt established in R3S1.
After capture commits, inject a failure while constructing the receipt response.
Restore response delivery, retrieve it twice, and verify stable receipt identity
and unchanged purchase, payment claim, credits and ledger.

Only the external provider/identity and one response-delivery failure are
substituted. No database writes are mocked. This does not test email delivery,
a receipt outbox, or a network disconnect after response transmission.
"""
import json
import sqlite3

from fastapi.testclient import TestClient
from playwright.sync_api import expect

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r4s3-merchant"


class ReceiptProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID

    def __init__(self):
        self.checkout_calls = 0
        self.verification_calls = 0

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        self.checkout_calls += 1
        return {"checkout_id": "checkout-r4s3",
                "checkout_url": "https://payments.example.test/checkout/r4s3",
                "merchant_environment": self.merchant_environment,
                "merchant_account_id": MERCHANT_ACCOUNT_ID}

    def verify_notification(self, *, raw_body, signature):
        assert signature == "synthetic-verified-r4s3"
        self.verification_calls += 1
        return json.loads(raw_body)


def _financial_snapshot():
    with sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True) as db:
        return {
            table: db.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            for table in ("credit_purchases", "credit_purchase_quotes",
                          "payment_credit_issuances", "cv_credit_lots", "cv_credit_history")
        }


def test_it_67_r4_s3_recover_receipt_delivery_without_repeating_payment(
    billing_client, monkeypatch, page,
):
    from app import main
    from app.api import customer_validation_entry as entry

    provider = ReceiptProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r4s3", ACCOUNT_ID, "prior-payment", 17))
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert selected.status_code == 201
    accepted = billing_client.post(
        f"/credit-quotes/{selected.json()['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200
    quote = accepted.json()
    started = billing_client.post("/credit-checkouts", json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert started.status_code == 201
    checkout = started.json()
    purchase_url = f"/credit-purchases/{checkout['purchase_id']}"
    params = {"customer_account_id": ACCOUNT_ID}
    event = {
        "event_id": "capture-r4s3", "payment_id": "payment-r4s3",
        "status": "captured", "purchase_id": checkout["purchase_id"],
        "customer_account_id": ACCOUNT_ID, "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"], "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    capture = billing_client.post("/payment-notifications", content=json.dumps(event),
        headers={"Content-Type": "application/json",
                 "Payment-Signature": "synthetic-verified-r4s3"})
    assert capture.status_code == 200
    paid = billing_client.get(purchase_url, params=params)
    assert paid.status_code == 200
    assert paid.json()["status"] == "paid"
    assert CycleStore().available_credits(ACCOUNT_ID) == 117
    committed = _financial_snapshot()
    assert len(committed["payment_credit_issuances"]) == 1
    assert len(committed["cv_credit_history"]) == 1

    failures = []

    def fail_receipt_response(*args, **kwargs):
        failures.append(True)
        raise RuntimeError("Injected in-app receipt delivery failure")

    with monkeypatch.context() as failure:
        failure.setattr(entry, "HTMLResponse", fail_receipt_response)
        with TestClient(main.app, raise_server_exceptions=False) as client:
            response = client.get(purchase_url + "/receipt", params=params)
        assert response.status_code == 500
    assert failures == [True], "The test must reach and fail receipt delivery."
    assert _financial_snapshot() == committed, (
        "IT-67R4S3: failed receipt delivery must not undo payment or issued credits."
    )
    assert billing_client.get(purchase_url, params=params).json() == paid.json()
    assert CycleStore().available_credits(ACCOUNT_ID) == 117

    receipt_ids = []
    for _ in range(2):
        retry = billing_client.get(purchase_url + "/receipt", params=params)
        assert retry.status_code == 200, "IT-67R4S3: receipt delivery must be retryable."
        assert retry.headers["content-type"].startswith("text/html")
        page.set_content(retry.text)
        for test_id, value in {
            "receipt-purchase-id": checkout["purchase_id"],
            "receipt-payment-id": event["payment_id"],
            "receipt-account-id": ACCOUNT_ID,
            "receipt-credit-quantity": "100",
            "available-credit-balance": "117",
        }.items():
            field = page.get_by_test_id(test_id)
            expect(field).to_be_visible()
            expect(field).to_have_text(value)
        receipt_id = page.get_by_test_id("receipt-id")
        expect(receipt_id).to_be_visible()
        receipt_ids.append(receipt_id.inner_text().strip())
        assert _financial_snapshot() == committed
        assert provider.checkout_calls == 1, "Receipt retry must not start another payment."
        assert provider.verification_calls == 1, "Receipt retry must not reapply confirmation."
    assert receipt_ids[0] and receipt_ids[0] == receipt_ids[1]