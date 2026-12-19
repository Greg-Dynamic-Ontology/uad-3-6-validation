"""IT-83R1S5. Only a trusted terminal failure with no refund releases a hold.

Proposed normalized evidence: refund.failed, definitive=True, refunded_cents=0.
The failure and release events share the request key and provider evidence.
"""
import json

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_release_a_hold_after_definitive_refund_failure(billing_client, tmp_path, monkeypatch):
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
    lookups = []

    class Provider:
        merchant_environment = "sandbox"
        merchant_account_id = "catalog-only"

        def request_refund(self, *, idempotency_key, **terms):
            sent.append(idempotency_key)
            return {"status": "pending", "refund_id": "provider-" + idempotency_key}

        def verify_refund(self, *, payment_id, idempotency_key, **kwargs):
            lookups.append((payment_id, idempotency_key))
            return dict(
                event_type="refund.failed", status="failed", definitive=True,
                refunded_cents=0, amount_cents=5000, currency="USD",
                refund_id="provider-refund-83", event_id="failure-83",
                payment_id="payment-83", purchase_id="purchase-83",
                customer_account_id=ACCOUNT_ID, idempotency_key="refund-83",
                merchant_environment=self.merchant_environment,
                merchant_account_id=self.merchant_account_id,
            )

    provider = Provider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    for key, quantity in (("refund-83", 10), ("other-83", 20)):
        validation_credits.request_credit_refund(
            store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
            purchase_id="purchase-83", lot_id="lot-83", quantity=quantity,
            idempotency_key=key, provider=provider,
        )

    def snapshot():
        with store.connection() as db:
            refunds = {key: json.loads(doc) for key, doc in db.execute(
                "SELECT request_key, document FROM credit_refunds WHERE account_id=?",
                (ACCOUNT_ID,),
            )}
            events = [(key, json.loads(doc)) for key, doc in db.execute(
                "SELECT event_id, document FROM cv_credit_history ORDER BY event_id")]
        return refunds, events

    held, before = snapshot()
    assert held["refund-83"]["status"] == held["other-83"]["status"] == "held"
    assert ledger.available_credits(ACCOUNT_ID) == 70
    first_effects = None
    for attempt in range(2):
        response = billing_client.post(
            "/credit-refunds/refund-83/reconcile",
            json={"customer_account_id": ACCOUNT_ID},
            headers={"Origin": str(billing_client.base_url).rstrip("/")},
        )
        assert response.is_success, response.text
        assert lookups and all(pair == ("payment-83", "refund-83") for pair in lookups)
        assert sent == ["refund-83", "other-83"]
        refunds, history = snapshot()
        assert ledger.available_credits(ACCOUNT_ID) == 80, (
            "Release only the 10 failed-refund credits, once", response.text)
        assert refunds["other-83"] == held["other-83"]
        assert refunds["refund-83"]["status"] == "failed"
        assert history[:len(before)] == before
        links = dict(customer_account_id=ACCOUNT_ID, idempotency_key="refund-83",
                     payment_id="payment-83", purchase_id="purchase-83", lot_id="lot-83",
                     refund_id="provider-refund-83", provider_event_id="failure-83",
                     issuance_event_id=held["refund-83"]["issuance_event_id"])
        effects = [(key, event) for key, event in history
                   if event["kind"] in {"refund_failed", "refund_hold_released",
                                        "refund_completed"}]
        assert [event["kind"] for _, event in effects] == [
            "refund_failed", "refund_hold_released"]
        for _, event in effects:
            assert links.items() <= event.items()
        assert effects[1][1]["quantity"] == 10
        if attempt == 0:
            first_effects = effects
        else:
            assert effects == first_effects
