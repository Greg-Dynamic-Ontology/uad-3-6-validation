"""IT-83R2S2. Escalate net consumed value without rewriting delivery evidence.

Proposed internal credit_disputes.document.financial_review object. The
customer-facing notification response must not expose investigation details.
"""
import json


from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_escalate_disputed_value_already_consumed(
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
        purchase = dict(
            purchase_id="purchase-83", payment_id="payment-83", status="paid",
            customer_account_id=ACCOUNT_ID, actor_id=USER_ID, **merchant,
            confirmed_at=cycles.now().isoformat(),
            accepted_quote=dict(quantity=500, price_cents=210000, currency="USD",
                                catalog_version="original-83"),
        )
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   ("purchase-83", ACCOUNT_ID, json.dumps(purchase)))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("lot-83", ACCOUNT_ID, "payment-83", 500))
        repo.record(kind="purchased_credits_issued", customer_account_id=ACCOUNT_ID,
                    lot_id="lot-83", purchase_id="purchase-83", payment_id="payment-83",
                    catalog_version="original-83", quantity=500, **merchant)

    account = {"customer_account_id": ACCOUNT_ID}
    response = billing_client.post(
        "/validation-cycles", params=account,
        headers={"Idempotency-Key": "delivered-before-dispute-83"},
        json={**account, "package_name": report.name, "xml_text": xml},
    )
    assert response.status_code in (200, 201), response.text
    cycle_id = response.json()["validation_cycle_id"]
    result = ledger.detail(cycle_id, ACCOUNT_ID)["current_result"]
    assert result is not None
    assert ledger.available_credits(ACCOUNT_ID) == 499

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
                amount_cents=210000, currency="USD", **merchant,
            )

        def request_refund(self, *, payment_id, **terms):
            dispatched.append(payment_id)
            return {"status": "pending", "refund_id": "refund-pending"}

    provider = Provider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    # These ten units are unavailable but have never funded a validation.
    validation_credits.request_credit_refund(
        store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
        purchase_id="purchase-83", lot_id="lot-83", quantity=10,
        idempotency_key="pending-83", provider=provider,
    )
    assert ledger.available_credits(ACCOUNT_ID) == 489

    def evidence():
        with store.connection() as db:
            return (
                [tuple(r) for r in db.execute("SELECT * FROM cv_results ORDER BY result_id")],
                [tuple(r) for r in db.execute("SELECT * FROM cv_validation_entitlements")],
                [tuple(r) for r in db.execute("SELECT * FROM credit_refunds")],
                [tuple(r) for r in db.execute(
                    "SELECT event_id, document FROM cv_credit_history ORDER BY event_id")],
            )

    before = evidence()
    debits = [key for key, doc in before[3]
              if json.loads(doc).get("event_type") == "validation_credit_consumed"]
    assert len(debits) == 1
    response = billing_client.post("/payment-notifications", content=b"offline-dispute",
                                   headers={"Payment-Signature": "test-signature"})
    assert response.is_success, response.text
    assert verified == [b"offline-dispute"]
    assert dispatched == ["payment-83"]
    assert ledger.available_credits(ACCOUNT_ID) == 0
    assert ledger.detail(cycle_id, ACCOUNT_ID)["current_result"] == result
    after = evidence()
    assert after[:3] == before[:3]
    assert after[3][:len(before[3])] == before[3]
    assert all(json.loads(doc).get("event_type") != "validation_credit_restored"
               for _, doc in after[3][len(before[3]):])
    with store.connection() as db:
        assert list(map(tuple, db.execute("SELECT lot_id, remaining FROM cv_credit_lots"))) == [
            ("lot-83", 0)]
        row = db.execute(
            "SELECT document FROM credit_disputes WHERE environment=? AND merchant=? AND dispute_id=?",
            ("sandbox", "catalog-only", "dispute-83"),
        ).fetchone()
    assert row is not None
    dispute = json.loads(row[0])
    assert dispute["quantity"] == 489
    assert dispute["payment_id"] == "payment-83"
    assert dispute["purchase_id"] == "purchase-83"
    review = dispute.get("financial_review")
    assert review, "IT-83R2S2 requires a durable financial review flag for consumed credits"
    assert review["status"] == "required"
    assert review["consumed_quantity"] == 1
    assert review["amount_cents"] == 420
    assert review["consumption_event_ids"] == debits
    assert "financial_review" not in response.json()
