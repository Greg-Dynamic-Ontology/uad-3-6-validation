"""IT-83R3S1. Signed changes track availability, so settlement has zero impact."""
import json

from playwright.sync_api import expect

from app.api import customer_validation_entry as entry
from app.services import validation_credits
from app.services.account_cycle_validation import CycleStore, now
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)
from tests.test_it_80_r4_s1_trace_balance_changes_to_originating_events import (
    OTHER, PRIVATE, history_store, record, snapshot,
)


def test_review_account_financial_activity(billing_client, history_store, page):
    store, expected, debit = history_store
    merchant = dict(merchant_environment="sandbox", merchant_account_id="catalog-only")
    payment = dict(customer_account_id=ACCOUNT_ID, purchase_id="purchase-8041",
                   payment_id="payment-8041", **merchant)
    with store.connection() as db:
        entry._initialize_purchases(db)
        purchase = dict(**payment, actor_id=USER_ID, status="paid", confirmed_at=now().isoformat(),
                        accepted_quote=dict(quantity=100, price_cents=50000,
                                            currency="USD", catalog_version="test-v1"))
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   (payment["purchase_id"], ACCOUNT_ID, json.dumps(purchase)))
        db.execute("UPDATE cv_credit_lots SET remaining=remaining+1 WHERE lot_id='paid-lot'")
        correction = record(db, kind="credit_adjustment", customer_account_id=ACCOUNT_ID,
                            lot_id="paid-lot", quantity=1, adjustment_id="correction-83",
                            corrects_event_id=int(debit), actor_id="synthetic-auditor")
        expected[correction] = ("adjustment", 1, "correction-83")
        record(db, kind="refund_completed", customer_account_id=OTHER,
               refund_id="private-refund-83", quantity=5)

    class Provider:
        merchant_environment = "sandbox"
        merchant_account_id = "catalog-only"

        def request_refund(self, **terms):
            return {"status": "pending", "refund_id": "provider-refund-83"}

    validation_credits.request_credit_refund(
        store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
        purchase_id=payment["purchase_id"], lot_id="paid-lot", quantity=10,
        idempotency_key="request-83", provider=Provider(),
    )
    validation_credits.complete_verified_refund(store, dict(
        **payment, event_type="refund.succeeded", status="succeeded", currency="USD",
        amount_cents=5000, idempotency_key="request-83", refund_id="provider-refund-83",
        event_id="success-83",
    ))
    before = snapshot(store)
    effects = [(str(key), json.loads(doc)["kind"]) for key, doc in before[0]
               if json.loads(doc).get("idempotency_key") == "request-83"]
    assert [kind for _, kind in effects] == ["refund_credits_held", "refund_completed"]
    expected[effects[0][0]] = ("refund hold", -10, "request-83")
    expected[effects[1][0]] = ("refund", 0, "provider-refund-83")

    denied = billing_client.get("/credit-packages", params={"customer_account_id": OTHER})
    assert denied.status_code in (403, 404)
    response = billing_client.get("/credit-packages", params={"customer_account_id": ACCOUNT_ID})
    assert response.status_code == 200
    assert snapshot(store) == before
    for marker in (PRIVATE, "private-refund-83"):
        assert marker not in response.text and marker not in denied.text

    page.route("**/*", lambda route: route.abort())
    page.set_content(response.text)
    expect(page.get_by_test_id("credit-history")).to_be_visible()
    actual = {}
    for row in page.get_by_test_id("credit-history-entry").all():
        def field(name):
            cell = row.get_by_test_id("history-" + name)
            expect(cell).to_be_visible()
            return cell.inner_text().strip()

        key = field("id")
        assert key not in actual
        actual[key] = (field("kind").casefold(), int(field("quantity")), field("origin"))
    assert actual == expected, "Financial history must include the hold and its completed refund"
    total = sum(change for _, change, _ in actual.values())
    assert total == CycleStore(store).available_credits(ACCOUNT_ID) == 96
    expect(page.get_by_test_id("available-credit-balance")).to_have_text(str(total))

