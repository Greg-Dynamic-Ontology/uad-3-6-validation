"""IT-83R1S2 RED. Proposed service and durable credit_refunds document contract.

The provider callback is a deterministic interleaving point. A separate
connection and the real validation API observe the hold before provider return.
No external provider call or final refund confirmation.
"""
import json

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api.customer_validation_entry import _initialize_purchases
from app.services import account_cycle_validation as cycles
from app.services import validation_credits
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_hold_credits_before_requesting_a_provider_refund(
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
    purchase = dict(
        purchase_id="purchase-83", payment_id="payment-83", status="paid",
        customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
        merchant_environment="sandbox", merchant_account_id="catalog-only",
        confirmed_at=cycles.now().isoformat(),
        accepted_quote=dict(quantity=100, price_cents=50000, currency="USD",
                            catalog_version="original-83"),
    )
    with store.connection() as db:
        _initialize_purchases(db)
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.VALIDATOR.value))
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
    expected = dict(
        customer_account_id=ACCOUNT_ID, actor_id=USER_ID, purchase_id="purchase-83",
        payment_id="payment-83", lot_id="lot-83", quantity=100, amount_cents=50000,
        currency="USD", idempotency_key="refund-83", status="held",
    )

    def check_hold():
        with store.connection() as db:
            rows = db.execute("SELECT document FROM credit_refunds").fetchall()
            assert len(rows) == 1
            document = json.loads(rows[0][0])
            assert expected.items() <= document.items()
        assert ledger.available_credits(ACCOUNT_ID) == 0

    observed = []

    class PendingProvider:
        def request_refund(self, *, payment_id, amount_cents, currency,
                           idempotency_key, **kwargs):
            check_hold()
            account = {"customer_account_id": ACCOUNT_ID}
            response = billing_client.post(
                "/validation-cycles", params=account,
                headers={"Idempotency-Key": "validation-during-refund-83"},
                json={**account, "package_name": report.name, "xml_text": xml},
            )
            assert response.status_code == 402, response.text
            check_hold()
            observed.append((payment_id, amount_cents, currency, idempotency_key))
            return {"status": "pending", "refund_id": "provider-83"}

    accept = getattr(validation_credits, "request_credit_refund", None)
    assert callable(accept), "IT-83R1S2 requires request_credit_refund"
    accept(store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
           purchase_id="purchase-83", lot_id="lot-83", quantity=100,
           idempotency_key="refund-83", provider=PendingProvider())
    assert observed == [("payment-83", 50000, "USD", "refund-83")]
    check_hold()

