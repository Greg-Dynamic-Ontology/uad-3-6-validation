"""IT-97R4S6: A sole appraiser can request a refund for financial review."""

import json
from unittest.mock import Mock

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api.customer_validation_entry import _initialize_purchases
from app.services import account_cycle_validation as cycles
from app.services.validation_credits import read_refund
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def test_request_a_refund_without_approving_or_executing_it(billing_client, tmp_path, monkeypatch):
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    provider = Mock(merchant_environment="sandbox", merchant_account_id="catalog-only")
    provider.request_refund.return_value = {"refund_id": "unexpected-dispatch"}
    monkeypatch.setattr(billing_client.app.state, "_configured_checkout", provider)
    purchase = dict(
        purchase_id="purchase-97", payment_id="payment-97", status="paid",
        customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
        merchant_environment="sandbox", merchant_account_id="catalog-only",
        confirmed_at=cycles.now().isoformat(),
        accepted_quote=dict(quantity=100, price_cents=50000, currency="USD",
                            catalog_version="original-97"),
    )
    with store.connection() as db:
        _initialize_purchases(db)
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, 'solo', '{}', CURRENT_TIMESTAMP)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   ("purchase-97", ACCOUNT_ID, json.dumps(purchase)))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("lot-97", ACCOUNT_ID, "payment-97", 100))
        cycles.CreditRepository(db).record(
            kind="purchased_credits_issued", customer_account_id=ACCOUNT_ID,
            lot_id="lot-97", purchase_id="purchase-97", payment_id="payment-97",
            merchant_environment="sandbox", catalog_version="original-97", quantity=100,
        )
        history = db.execute("SELECT document FROM cv_credit_history ORDER BY event_id").fetchall()
    assert ledger.available_credits(ACCOUNT_ID) == 100
    key = "personal-refund-97"
    body = dict(customer_account_id=ACCOUNT_ID, purchase_id="purchase-97", lot_id="lot-97", quantity=10)
    response = billing_client.post("/credit-refunds", json=body, headers={
        "Origin": str(billing_client.base_url).rstrip("/"), "Idempotency-Key": key,
    })
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "pending_review"
    replay = billing_client.post("/credit-refunds", json=body, headers={
        "Origin": str(billing_client.base_url).rstrip("/"), "Idempotency-Key": key,
    })
    assert replay.status_code == 202 and replay.json() == response.json()
    provider.request_refund.assert_not_called()
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM credit_refunds").fetchone()[0] == 1
        request = read_refund(db, ACCOUNT_ID, key)
        assert request and dict(**body, actor_id=USER_ID, status="pending_review").items() <= request.items()
        assert not request.get("approved_by") and not request.get("refund_id")
        assert db.execute("SELECT remaining FROM cv_credit_lots WHERE lot_id='lot-97'").fetchone()[0] == 100
        assert db.execute("SELECT document FROM cv_credit_history ORDER BY event_id").fetchall() == history
