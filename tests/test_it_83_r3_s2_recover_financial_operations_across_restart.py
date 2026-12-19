"""IT-83R3S2. Recover a committed refund hold after losing the provider response.

Proposed IS-7 link: refund_hold_released.corrects_event_id identifies the
original hold. The release retains its own actor, reason and effective time.
"""
import json
import subprocess
import sys

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_recover_financial_operations_across_restart(billing_client, tmp_path, monkeypatch):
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
    request = dict(customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
                   purchase_id="purchase-83", lot_id="lot-83", quantity=10,
                   idempotency_key="refund-83")
    # End the original process at the provider boundary after the hold commits.
    worker = """
import json
import sys
from pathlib import Path
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.validation_credits import request_credit_refund

class OfflineProvider:
    merchant_environment = "sandbox"
    merchant_account_id = "catalog-only"

    def request_refund(self, **terms):
        print(json.dumps(terms), flush=True)
        raise SystemExit(83)

request_credit_refund(store=CustomerValidationStore(Path(sys.argv[1])),
                      provider=OfflineProvider(), **json.loads(sys.argv[2]))
"""
    result = subprocess.run([sys.executable, "-c", worker, str(store.path), json.dumps(request)],
                            capture_output=True, text=True, timeout=30, cwd=cycles.ROOT)
    assert result.returncode == 83, result.stderr
    dispatch = json.loads(result.stdout.strip().splitlines()[-1])
    assert dispatch["idempotency_key"] == "refund-83" and dispatch["amount_cents"] == 5000

    def snapshot():
        reopened = CustomerValidationStore(store.path)
        with reopened.connection() as db:
            events = list(map(tuple, db.execute(
                "SELECT event_id, document FROM cv_credit_history ORDER BY event_id")))
            terms = db.execute("SELECT document FROM credit_purchases WHERE purchase_id=?",
                               ("purchase-83",)).fetchone()[0]
            refund = validation_credits.read_refund(db, ACCOUNT_ID, "refund-83")
        return events, terms, refund, cycles.CycleStore(reopened).available_credits(ACCOUNT_ID)

    before, terms, held, balance = snapshot()
    assert held["status"] == "held" and balance == 90
    holds = [key for key, doc in before if json.loads(doc)["kind"] == "refund_credits_held"]
    assert len(holds) == 1
    for attempt in range(2):
        validation_credits.request_credit_refund(
            store=CustomerValidationStore(store.path), provider=provider, **request)
        assert sent == [], "Recovery must never dispatch another refund"
        response = billing_client.post(
            "/credit-refunds/refund-83/reconcile", json={"customer_account_id": ACCOUNT_ID},
            headers={"Origin": str(billing_client.base_url).rstrip("/")},
        )
        assert response.is_success, response.text
        current = snapshot()
        events, purchase_terms, refund, available = current
        assert purchase_terms == terms and events[:len(before)] == before
        assert available == 100 and refund["status"] == "failed"
        if attempt == 0:
            recovered = current
        else:
            assert current == recovered

    assert lookups == [("payment-83", "refund-83")]
    added = [json.loads(doc) for _, doc in events[len(before):]]
    assert [e["kind"] for e in added] == ["refund_failed", "refund_hold_released"]
    release = added[-1]
    assert release["quantity"] == 10 and release["provider_event_id"] == "failure-83"
    assert release["idempotency_key"] == "refund-83" and release["lot_id"] == "lot-83"
    assert release.get("corrects_event_id") == holds[0], "Link the release to its original hold"
    assert release["actor_id"] and release["reason"].strip() and release["effective_at"]
