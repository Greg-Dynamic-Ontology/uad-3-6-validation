"""IT-83R1S4. Recover a lost refund response without a second dispatch.

Proposed POST /credit-refunds/{request_key}/reconcile mirrors purchase recovery.
The provider lookup uses the original payment and request key because the
dispatch timed out before UAD received a provider refund ID.
"""
import json

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_keep_an_uncertain_refund_unresolved(billing_client, tmp_path, monkeypatch):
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
    sent = []
    queries = []

    class Provider:
        merchant_environment = "sandbox"
        merchant_account_id = "catalog-only"

        def request_refund(self, **terms):
            sent.append(terms)
            raise TimeoutError("Response lost after dispatch")

        def verify_refund(self, *, payment_id, idempotency_key, **kwargs):
            queries.append((payment_id, idempotency_key))
            if len(queries) == 1:
                raise TimeoutError("No reliable outcome yet")
            return dict(evidence, event_id="lookup-83")

    provider = Provider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    request = dict(
        customer_account_id=ACCOUNT_ID, actor_id=USER_ID, purchase_id="purchase-83",
        lot_id="lot-83", quantity=10, idempotency_key="refund-83", provider=provider,
    )
    try:
        result = validation_credits.request_credit_refund(store=store, **request)
    except TimeoutError:
        pass  # The durable state must survive a transport exception.
    else:
        assert result["status"] in {"held", "pending", "unresolved"}

    account = {"customer_account_id": ACCOUNT_ID}
    base = "/credit-refunds/refund-83"
    # Reopen the store to avoid relying on in-memory dispatch state.
    store = CustomerValidationStore()
    ledger = cycles.CycleStore(store)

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

    def check_pending():
        record, history = snapshot()
        assert record["status"] in {"held", "pending", "unresolved"}
        assert record["payment_id"] == "payment-83"
        assert record["purchase_id"] == "purchase-83"
        assert record["quantity"] == 10 and record["amount_cents"] == 5000
        assert sum(e["kind"] == "refund_credits_held" for _, e in history) == 1
        assert not any(e["kind"] in {"refund_completed", "refund_failed",
                                     "refund_hold_released"} for _, e in history)
        assert billing_client.get(base + "/confirmation", params=account).status_code == 409
        assert len(sent) == 1

    def reconcile():
        return billing_client.post(base + "/reconcile", json=account,
                                   headers={"Origin": str(billing_client.base_url).rstrip("/")})

    check_pending()
    retry = validation_credits.request_credit_refund(store=store, **request)
    assert retry["status"] in {"held", "pending", "unresolved"}
    check_pending()

    unavailable = reconcile()
    assert unavailable.status_code == 503, unavailable.text
    assert queries == [("payment-83", "refund-83")]
    check_pending()

    recovered = reconcile()
    assert recovered.is_success, recovered.text
    assert queries == [("payment-83", "refund-83")] * 2
    assert reconcile().is_success
    record, history = snapshot()
    assert record["status"] == "completed"
    assert record["refund_id"] == "provider-83"
    assert len(sent) == 1
    assert sum(e["kind"] == "refund_credits_held" for _, e in history) == 1
    completed = [e for _, e in history if e["kind"] == "refund_completed"]
    assert len(completed) == 1
    assert completed[0]["idempotency_key"] == "refund-83"
    assert completed[0]["refund_id"] == "provider-83"
    receipt = billing_client.get(base + "/confirmation", params=account)
    assert receipt.status_code == 200
    assert receipt.json()["refund_id"] == "provider-83"
