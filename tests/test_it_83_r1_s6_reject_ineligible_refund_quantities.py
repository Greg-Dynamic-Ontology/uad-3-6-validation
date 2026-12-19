"""IT-83R1S6. IT-69R1S5 requires the eligible unused quantity on rejection."""
import json
import re

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_reject_ineligible_refund_quantities(billing_client, tmp_path):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    purchase = dict(
        purchase_id="purchase-83", payment_id="payment-83", status="paid",
        customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
        merchant_environment="sandbox", merchant_account_id="catalog-only",
        confirmed_at=cycles.now().isoformat(),
        accepted_quote=dict(quantity=100, price_cents=50000, currency="USD",
                            catalog_version="original-83"),
    )
    with store.connection() as db:
        entry._initialize_purchases(db)
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   ("purchase-83", ACCOUNT_ID, json.dumps(purchase)))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("lot-83", ACCOUNT_ID, "payment-83", 100))
        cycles.CreditRepository(db).record(
            kind="purchased_credits_issued", customer_account_id=ACCOUNT_ID,
            lot_id="lot-83", purchase_id="purchase-83", payment_id="payment-83",
            merchant_environment="sandbox", catalog_version="original-83", quantity=100,
        )
    assert ledger.available_credits(ACCOUNT_ID) == 100

    sent = []

    class Provider:
        merchant_environment = "sandbox"
        merchant_account_id = "catalog-only"

        def request_refund(self, *, idempotency_key, **terms):
            sent.append(idempotency_key)
            return {"status": "pending", "refund_id": "provider-" + idempotency_key}

    provider = Provider()

    def request(key, quantity):
        return validation_credits.request_credit_refund(
            store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
            purchase_id="purchase-83", lot_id="lot-83", quantity=quantity,
            idempotency_key=key, provider=provider,
        )

    with store.connection() as db:
        repo = cycles.CreditRepository(db)
        lot = validation_credits.ValidationCreditLot("lot-83", ACCOUNT_ID, "payment-83", 100)
        validation_credits.consume_validation_credit(lot, USER_ID, repo, repo)

    request("settled", 10)
    validation_credits.complete_verified_refund(store, dict(
        event_type="refund.succeeded", status="succeeded", event_id="event-83",
        refund_id="provider-settled", idempotency_key="settled",
        payment_id="payment-83", purchase_id="purchase-83", customer_account_id=ACCOUNT_ID,
        amount_cents=5000, currency="USD", merchant_environment="sandbox",
        merchant_account_id="catalog-only",
    ))
    request("pending", 20)
    assert ledger.available_credits(ACCOUNT_ID) == 69

    def snapshot():
        with store.connection() as db:
            refunds = dict(db.execute(
                "SELECT request_key, document FROM credit_refunds WHERE account_id=?",
                (ACCOUNT_ID,),
            ))
            history = list(db.execute(
                "SELECT event_id, document FROM cv_credit_history ORDER BY event_id"))
        return refunds, history

    before = snapshot()
    assert json.loads(before[0]["settled"])["status"] == "completed"
    assert json.loads(before[0]["pending"])["status"] == "held"
    with pytest.raises(ValueError) as rejection:
        request("excess", 70)

    assert sent == ["settled", "pending"]
    assert ledger.available_credits(ACCOUNT_ID) == 69
    assert snapshot() == before
    explanation = str(rejection.value)
    assert re.search(r"\b69\b", explanation), (
        "Identify the 69 eligible unused credits in the rejection", explanation)
    assert re.search(r"\b(unused|available|unconsumed|unheld)\b", explanation, re.I), (
        "Explain which credits qualify for a refund", explanation)
