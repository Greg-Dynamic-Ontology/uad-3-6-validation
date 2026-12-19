"""IT-83R2S4. Exercise overlapping holds through deterministic delivery orders.

Proposed internal conflict evidence: a reconciliation_required history entry
linking a successful refund to the reversal of its full payment.
"""
import json

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("first,resolution,refund_status", [
    ("refund", "retained", "failed"),
    ("dispute", "reversed", "failed"),
    ("refund", "reversed", "succeeded"),
])
def test_coordinate_refunds_and_disputes_for_the_same_payment(
    billing_client, tmp_path, monkeypatch, first, resolution, refund_status,
):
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

        def verify_notification(self, *, raw_body, signature):
            assert signature == "test-signature"
            assert raw_body in (b"open", b"resolve", b"refund")
            common = dict(payment_id="payment-83", purchase_id="purchase-83",
                          customer_account_id=ACCOUNT_ID, currency="USD",
                          merchant_environment=self.merchant_environment,
                          merchant_account_id=self.merchant_account_id,
                          event_id=raw_body.decode("ascii") + "-83")
            if raw_body == b"refund":
                return dict(**common, event_type="refund.succeeded", status="succeeded",
                            amount_cents=5000, idempotency_key="refund-83",
                            refund_id="provider-refund-83")
            opening = raw_body == b"open"
            return dict(**common, dispute_id="dispute-83", amount_cents=50000,
                        event_type="dispute.opened" if opening else "dispute.resolved",
                        status="open" if opening else resolution)

    provider = Provider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    validation_credits.request_credit_refund(
        store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
        purchase_id="purchase-83", lot_id="lot-83", quantity=10,
        idempotency_key="refund-83", provider=provider,
    )
    assert ledger.available_credits(ACCOUNT_ID) == 90

    def deliver(action):
        if action == "refund" and refund_status == "failed":
            response = billing_client.post(
                "/credit-refunds/refund-83/reconcile",
                json={"customer_account_id": ACCOUNT_ID},
                headers={"Origin": str(billing_client.base_url).rstrip("/")},
            )
            assert lookups and all(pair == ("payment-83", "refund-83") for pair in lookups)
        else:
            response = billing_client.post(
                "/payment-notifications", content=action.encode("ascii"),
                headers={"Payment-Signature": "test-signature"},
            )
        assert response.is_success, response.text

    deliver("open")
    assert ledger.available_credits(ACCOUNT_ID) == 0
    actions = ("refund", "resolve") if first == "refund" else ("resolve", "refund")
    deliver(actions[0])
    assert ledger.available_credits(ACCOUNT_ID) == 0, "Disputed credits became spendable"
    deliver(actions[1])
    for replay in (None, *actions):
        if replay:
            deliver(replay)
        assert sent == ["refund-83"]
        assert ledger.available_credits(ACCOUNT_ID) == (100 if resolution == "retained" else 0)
        with store.connection() as db:
            refund = validation_credits.read_refund(db, ACCOUNT_ID, "refund-83")
            history = [json.loads(doc) for doc, in db.execute(
                "SELECT document FROM cv_credit_history ORDER BY event_id")]
        assert refund["status"] == ("completed" if refund_status == "succeeded" else "failed")
        kinds = [event["kind"] for event in history]
        assert kinds.count("refund_completed") == int(refund_status == "succeeded")
        assert kinds.count("refund_failed") == int(refund_status == "failed")
        if refund_status == "succeeded":
            removed = [e["quantity"] for e in history if e["kind"] == "dispute_credits_removed"]
            assert removed == [90]
            conflicts = [e for e in history if e["kind"] == "reconciliation_required"]
            assert len(conflicts) == 1, "Refund and full payment reversal need reconciliation"
            links = dict(payment_id="payment-83", dispute_id="dispute-83",
                         refund_id="provider-refund-83", quantity=10)
            assert links.items() <= conflicts[0].items()
