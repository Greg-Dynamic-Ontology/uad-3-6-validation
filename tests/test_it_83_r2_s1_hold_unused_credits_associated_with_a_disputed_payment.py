"""IT-83R2S1. Verified dispute holds only unused units of the affected purchase.

Proposed normalized event dispute.opened and durable dispute_credits_held
history entry. Only the provider and authenticated identity are substitutes.
"""
import json

import pytest

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_hold_unused_credits_associated_with_a_disputed_payment(
    billing_client, tmp_path, monkeypatch,
):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    report = manifest.parent / json.loads(
        manifest.read_text(encoding="utf-8-sig"))["report_path"]
    xml = report.read_text(encoding="utf-8-sig")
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
    dispatched = []

    class Provider:
        merchant_environment = "sandbox"
        merchant_account_id = "catalog-only"

        def verify_notification(self, *, raw_body, signature):
            if (raw_body, signature) != (b"offline-dispute", "test-signature"):
                raise ValueError("Untrusted notification")
            verified.append(raw_body)
            return dict(
                event_type="dispute.opened", status="open", event_id="opened-83",
                dispute_id="dispute-83", customer_account_id=ACCOUNT_ID,
                payment_id="payment-83", purchase_id="purchase-83",
                amount_cents=50000, currency="USD", **merchant,
            )

        def request_refund(self, *, payment_id, **terms):
            dispatched.append(payment_id)
            return {"status": "pending", "refund_id": "refund-other"}

    provider = Provider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    response = billing_client.post("/payment-notifications", content=b"offline-dispute",
                                   headers={"Payment-Signature": "test-signature"})
    assert verified == [b"offline-dispute"]
    assert response.is_success, response.text
    assert ledger.available_credits(ACCOUNT_ID) == 100
    with store.connection() as db:
        assert dict(db.execute("SELECT lot_id, remaining FROM cv_credit_lots")) == {
            "lot-83": 0, "lot-other": 100,
        }
        history = [json.loads(row[0]) for row in db.execute(
            "SELECT document FROM cv_credit_history ORDER BY event_id")]
    holds = [event for event in history if event.get("kind") == "dispute_credits_held"]
    assert len(holds) == 1
    expected = dict(customer_account_id=ACCOUNT_ID, dispute_id="dispute-83",
                    purchase_id="purchase-83", payment_id="payment-83",
                    lot_id="lot-83", quantity=99)
    assert expected.items() <= holds[0].items()

    def request_refund(suffix, quantity):
        return validation_credits.request_credit_refund(
            store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
            purchase_id=f"purchase-{suffix}", lot_id=f"lot-{suffix}", quantity=quantity,
            idempotency_key=f"refund-{suffix}", provider=provider,
        )

    with pytest.raises(ValueError):
        request_refund("83", 1)
    assert dispatched == []
    assert ledger.available_credits(ACCOUNT_ID) == 100

    # Reserve the unrelated purchase so only disputed units could fund validation.
    request_refund("other", 100)
    assert dispatched == ["payment-other"]
    assert ledger.available_credits(ACCOUNT_ID) == 0
    account = {"customer_account_id": ACCOUNT_ID}
    response = billing_client.post(
        "/validation-cycles", params=account,
        headers={"Idempotency-Key": "validation-during-dispute-83"},
        json={**account, "package_name": report.name, "xml_text": xml},
    )
    assert response.status_code == 402, response.text
    assert ledger.available_credits(ACCOUNT_ID) == 0
