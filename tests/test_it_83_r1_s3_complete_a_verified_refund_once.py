"""IT-83R1S3. Offline provider, real hold, notification route and SQLite.

Proposed adapter event type refund.succeeded, refund_completed history event,
and account-scoped JSON GET /credit-refunds/{request_key}/confirmation.
"""
import json

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_complete_a_verified_refund_once(billing_client, tmp_path, monkeypatch):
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

    evidence = dict(
        event_type="refund.succeeded", status="succeeded", refund_id="provider-83",
        customer_account_id=ACCOUNT_ID, purchase_id="purchase-83", payment_id="payment-83",
        idempotency_key="refund-83", amount_cents=5000, currency="USD",
        merchant_environment="sandbox", merchant_account_id="catalog-only",
    )
    deliveries = {b"first": "event-1", b"second": "event-2"}
    verified = []
    dispatched = []

    class Provider:
        merchant_environment = "sandbox"
        merchant_account_id = "catalog-only"

        def request_refund(self, **terms):
            dispatched.append(terms)
            return {"status": "pending", "refund_id": "provider-83"}

        def verify_notification(self, *, raw_body, signature):
            if signature != "test-signature" or raw_body not in deliveries:
                raise ValueError("Untrusted test notification")
            verified.append(raw_body)
            return dict(evidence, event_id=deliveries[raw_body])

    provider = Provider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    validation_credits.request_credit_refund(
        store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
        purchase_id="purchase-83", lot_id="lot-83", quantity=10,
        idempotency_key="refund-83", provider=provider,
    )

    def snapshot():
        with store.connection() as db:
            row = db.execute(
                "SELECT document FROM credit_refunds WHERE account_id=? AND request_key=?",
                (ACCOUNT_ID, "refund-83"),
            ).fetchone()
            history = [(key, json.loads(doc)) for key, doc in db.execute(
                "SELECT event_id, document FROM cv_credit_history ORDER BY event_id")]
        assert ledger.available_credits(ACCOUNT_ID) == 90
        return json.loads(row[0]), history

    held, before = snapshot()
    assert held["status"] == "held"
    issuance = next(key for key, event in before
                    if event["kind"] == "purchased_credits_issued")
    links = dict(payment_id="payment-83", purchase_id="purchase-83",
                 issuance_event_id=issuance, lot_id="lot-83", quantity=10,
                 amount_cents=5000, currency="USD", refund_id="provider-83")
    completed = None
    for body in (b"first", b"first", b"second"):
        response = billing_client.post("/payment-notifications", content=body,
                                       headers={"Payment-Signature": "test-signature"})
        assert response.is_success, response.text
        refund, history = snapshot()
        assert refund["status"] == "completed", "Verified refund must settle the hold"
        assert links.items() <= refund.items()
        assert history[:len(before)] == before
        removals = [(key, event) for key, event in history
                    if event["kind"] == "refund_completed"]
        assert len(removals) == 1
        assert links.items() <= removals[0][1].items()
        if completed is None:
            completed = removals[0]
        assert removals[0] == completed

    assert verified == [b"first", b"first", b"second"]
    assert len(dispatched) == 1
    confirmation = billing_client.get(
        "/credit-refunds/refund-83/confirmation", params={"customer_account_id": ACCOUNT_ID},
    )
    assert confirmation.status_code == 200, confirmation.text
    receipt = confirmation.json()
    assert receipt["status"] == "completed"
    for field in ("purchase_id", "refund_id", "quantity", "amount_cents", "currency"):
        assert receipt[field] == links[field]
