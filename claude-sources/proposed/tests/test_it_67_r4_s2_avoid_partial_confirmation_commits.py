"""IT-67R4S2: rollback partial confirmation and retry the same payment.

SQLite triggers inject actual write failures into the temporary database:
credit-lot insert, issuance-history insert, and final purchase update.
The final failure happens after the payment claim, lot and history were written,
but before the surrounding transaction commits. Triggers are test-only and
removed before retry. No application storage methods are mocked.

The provider represents one previously captured payment; repeated notifications
are not new payments. This covers write failures before commit, not disk loss
after commit or operating-system durability guarantees.
"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r4s2-merchant"


class CapturedPaymentProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID

    def __init__(self):
        self.checkout_calls = 0
        self.verification_calls = 0

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        self.checkout_calls += 1
        return {"checkout_id": "checkout-r4s2",
                "checkout_url": "https://payments.example.test/checkout/r4s2",
                "merchant_environment": self.merchant_environment,
                "merchant_account_id": MERCHANT_ACCOUNT_ID}

    def verify_notification(self, *, raw_body, signature):
        assert signature == "synthetic-verified-r4s2"
        self.verification_calls += 1
        return json.loads(raw_body)


def _snapshot():
    with sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {
            table: db.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            if table in tables else []
            for table in ("credit_purchases", "credit_purchase_quotes",
                          "cv_credit_lots", "cv_credit_history", "payment_credit_issuances")
        }


@pytest.mark.parametrize("failure_point,operation,table", [
    ("credit-lot", "INSERT", "cv_credit_lots"),
    ("issuance-history", "INSERT", "cv_credit_history"),
    ("purchase-confirmation", "UPDATE", "credit_purchases"),
])
def test_it_67_r4_s2_avoid_partial_confirmation_commits(
    billing_client, monkeypatch, failure_point, operation, table,
):
    from app import main
    from app.api import customer_validation_entry as entry

    provider = CapturedPaymentProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r4s2", ACCOUNT_ID, "prior-payment", 17))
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
    purchase_id = checkout["purchase_id"]
    before = _snapshot()
    event = {
        "event_id": "capture-r4s2", "payment_id": "payment-r4s2",
        "status": "captured", "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID, "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"], "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    headers = {"Content-Type": "application/json",
               "Payment-Signature": "synthetic-verified-r4s2"}
    # Identifiers are fixed test parameters, never supplied by a customer.
    with CustomerValidationStore().connection() as db:
        db.execute(f"""CREATE TRIGGER fail_confirmation_write
            BEFORE {operation} ON {table}
            BEGIN SELECT RAISE(ABORT, 'injected confirmation storage failure'); END""")
    try:
        with TestClient(main.app, raise_server_exceptions=False) as client:
            failed = client.post("/payment-notifications",
                                 content=json.dumps(event), headers=headers)
        assert failed.status_code in {500, 503}, (
            "A failed commit must not be acknowledged as a successful confirmation; "
            f"got HTTP {failed.status_code} at {failure_point}."
        )
        assert provider.verification_calls == 1
        assert _snapshot() == before, (
            f"IT-67R4S2: failure at {failure_point} must roll back purchase, "
            "payment claim, credit lot, and issuance history together."
        )
        assert CycleStore().available_credits(ACCOUNT_ID) == 17
        status = billing_client.get(f"/credit-purchases/{purchase_id}",
                                   params={"customer_account_id": ACCOUNT_ID})
        assert status.status_code == 200
        assert status.json()["status"] == "pending"
    finally:
        with CustomerValidationStore().connection() as db:
            db.execute("DROP TRIGGER IF EXISTS fail_confirmation_write")

    retry = billing_client.post("/payment-notifications",
                                content=json.dumps(event), headers=headers)
    assert retry.status_code == 200, (
        f"IT-67R4S2: retry the same capture after storage recovers; got {retry.status_code}."
    )
    assert provider.checkout_calls == 1, "Recovery must not start another payment."
    assert provider.verification_calls == 2
    after = _snapshot()
    assert len(after["cv_credit_lots"]) == 2
    assert after["cv_credit_lots"][0] == before["cv_credit_lots"][0]
    assert after["cv_credit_lots"][1][1:] == (ACCOUNT_ID, event["payment_id"], 100)
    assert len(after["payment_credit_issuances"]) == 1
    assert len(after["cv_credit_history"]) == 1
    issuance = json.loads(after["cv_credit_history"][0][1])
    assert issuance["purchase_id"] == purchase_id
    assert issuance["payment_id"] == event["payment_id"]
    assert issuance["quantity"] == 100
    assert CycleStore().available_credits(ACCOUNT_ID) == 117
    paid = billing_client.get(f"/credit-purchases/{purchase_id}",
                             params={"customer_account_id": ACCOUNT_ID})
    assert paid.status_code == 200
    assert paid.json()["status"] == "paid"
    assert paid.json()["accepted_quote"] == quote
    # A further replay must not duplicate the recovered issuance.
    replay = billing_client.post("/payment-notifications",
                                 content=json.dumps(event), headers=headers)
    assert replay.status_code == 200
    assert _snapshot() == after
    assert provider.checkout_calls == 1