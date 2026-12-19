"""IT-83R2S3. Proposed normalized dispute.resolved notification contract."""
import json

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("resolution,outcome,remaining", [
    ("retained", "released", 99),
    ("reversed", "removed", 0),
])
def test_apply_a_verified_dispute_resolution(
    billing_client, tmp_path, monkeypatch, resolution, outcome, remaining,
):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    merchant = dict(merchant_environment="sandbox", merchant_account_id="catalog-only")
    with store.connection() as db:
        entry._initialize_purchases(db)
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.VALIDATOR.value))
        repo = cycles.CreditRepository(db)
        for suffix in ("83", "other"):
            purchase_id = f"purchase-{suffix}"
            payment_id = f"payment-{suffix}"
            lot_id = f"lot-{suffix}"
            purchase = dict(
                purchase_id=purchase_id, payment_id=payment_id, status="paid",
                customer_account_id=ACCOUNT_ID, actor_id=USER_ID, **merchant,
                confirmed_at=cycles.now().isoformat(),
                accepted_quote=dict(quantity=100, price_cents=50000, currency="USD",
                                    catalog_version="original-83"),
            )
            db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                       (purchase_id, ACCOUNT_ID, json.dumps(purchase)))
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                       (lot_id, ACCOUNT_ID, payment_id, 100))
            repo.record(kind="purchased_credits_issued", customer_account_id=ACCOUNT_ID,
                        lot_id=lot_id, purchase_id=purchase_id, payment_id=payment_id,
                        catalog_version="original-83", quantity=100, **merchant)
        lot = validation_credits.ValidationCreditLot("lot-83", ACCOUNT_ID, "payment-83", 100)
        validation_credits.consume_validation_credit(lot, USER_ID, repo, repo)
    assert ledger.available_credits(ACCOUNT_ID) == 199

    verified = []
    linkage = dict(dispute_id="dispute-83", payment_id="payment-83",
                   purchase_id="purchase-83", customer_account_id=ACCOUNT_ID)

    class Provider:
        merchant_environment = "sandbox"
        merchant_account_id = "catalog-only"

        def verify_notification(self, *, raw_body, signature):
            assert signature == "test-signature"
            verified.append(raw_body)
            opening = raw_body == b"opened-83"
            return dict(**merchant, **linkage, amount_cents=50000, currency="USD",
                        event_id=raw_body.decode("ascii"),
                        event_type="dispute.opened" if opening else "dispute.resolved",
                        status="open" if opening else resolution)

    monkeypatch.setattr(entry, "_checkout_provider", Provider())

    def notify(body):
        response = billing_client.post("/payment-notifications", content=body,
                                       headers={"Payment-Signature": "test-signature"})
        assert response.is_success, response.text

    notify(b"opened-83")
    assert ledger.available_credits(ACCOUNT_ID) == 100
    for delivery in (b"resolved-83", b"resolved-83", b"redelivery-83"):
        notify(delivery)
        with store.connection() as db:
            assert dict(db.execute("SELECT lot_id, remaining FROM cv_credit_lots")) == {
                "lot-83": remaining, "lot-other": 100,
            }
            row = db.execute(
                "SELECT document FROM credit_disputes WHERE environment=? AND merchant=? AND dispute_id=?",
                ("sandbox", "catalog-only", "dispute-83"),
            ).fetchone()
            dispute = json.loads(row[0])
            assert linkage.items() <= dispute.items()
            assert dispute["status"] == resolution
            history = [json.loads(row[0]) for row in db.execute(
                "SELECT document FROM cv_credit_history ORDER BY event_id")]
        resolutions = [event for event in history if event.get("kind") in
                       ("dispute_credits_released", "dispute_credits_removed")]
        assert len(resolutions) == 1
        expected = dict(**linkage, lot_id="lot-83", quantity=99,
                        kind=f"dispute_credits_{outcome}")
        assert expected.items() <= resolutions[0].items()
        assert ledger.available_credits(ACCOUNT_ID) == 100 + remaining
    assert verified == [b"opened-83", b"resolved-83", b"resolved-83", b"redelivery-83"]
