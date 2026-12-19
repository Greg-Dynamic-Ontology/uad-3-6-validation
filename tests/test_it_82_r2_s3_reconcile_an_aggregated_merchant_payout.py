"""IT-82R2S3. Offline automatic payout, using the configured Stripe adapter.

Proposed internal merchant_payouts.document contract. Difference is reported
payout minus summed transaction net. A discrepancy needs durable review.
"""
import hashlib
import hmac
import json
import time

import httpx
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import _credits
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, MERCHANT_ACCOUNT_ID, TEST_KEY, billing_client,
)
from tests.test_it_82_r2_s2_record_the_approved_business_payout_arrangement import (
    DESTINATION, configured_sandbox, sandbox,
)


@pytest.mark.parametrize("sandbox", [DESTINATION], indirect=True)
@pytest.mark.parametrize("difference,status", [(0, "reconciled"), (-100, "needs_review")])
def test_reconcile_an_aggregated_merchant_payout(
    billing_client, sandbox, monkeypatch, difference, status,
):
    store = CustomerValidationStore()
    CycleStore(store).initialize()
    payout_id = "po_IT82Aggregate"
    rows = []

    def add(kind, source, amount, fee):
        rows.append(dict(id=f"txn_IT82_{len(rows)}", object="balance_transaction",
                         type=kind, source=source, currency="usd", amount=amount,
                         fee=fee, net=amount-fee))

    with store.connection() as db:
        entry._initialize_purchases(db)
        for suffix, gross, fee in (("A", 50000, 1500), ("B", 210000, 6100)):
            add("charge", "ch_" + suffix, gross, fee)
            payment = "pi_" + suffix
            settlement = dict(payment_id=payment, charge_id="ch_" + suffix,
                              balance_transaction_id=rows[-1]["id"], currency="USD",
                              gross_cents=gross, fee_cents=fee, net_cents=gross-fee)
            purchase = dict(purchase_id="purchase-" + suffix, customer_account_id=ACCOUNT_ID,
                            merchant_environment="sandbox", merchant_account_id=MERCHANT_ACCOUNT_ID,
                            payment_id=payment, status="paid", merchant_settlement=settlement)
            db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                       (purchase["purchase_id"], ACCOUNT_ID, json.dumps(purchase)))
    add("refund", "re_IT82", -5000, 0)
    add("adjustment", "dp_IT82", -400, 0)
    before = _credits()
    computed = 247000  # 260000 gross - 7600 fees - 5000 refund - 400 adjustment
    original = httpx.HTTPTransport.handle_request
    pages = []

    def respond(transport, request):
        assert request.method == "GET" and request.url.scheme == "https"
        assert request.url.host == "api.stripe.com" and request.url.port in (None, 443)
        assert request.headers["authorization"] == "Bearer " + TEST_KEY
        if request.url.path == "/v1/account":
            return original(transport, request)
        assert request.url.path == "/v1/balance_transactions"
        assert request.url.params["payout"] == payout_id
        cursor = request.url.params.get("starting_after")
        assert cursor in (None, rows[1]["id"])
        pages.append(cursor)
        return httpx.Response(200, json=dict(object="list", has_more=cursor is None,
                                             data=rows[:2] if cursor is None else rows[2:]))

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    timestamp = int(time.time())
    payout = dict(object="payout", id=payout_id, livemode=False, automatic=True,
                  destination=DESTINATION, currency="usd", amount=computed+difference,
                  status="paid", reconciliation_status="completed")
    raw = json.dumps(dict(object="event", id="evt_IT82Aggregate", livemode=False,
                          type="payout.reconciliation_completed", created=timestamp,
                          data={"object": payout})).encode()
    digest = hmac.new(b"whsec_IT82Synthetic", str(timestamp).encode() + b"." + raw,
                      hashlib.sha256).hexdigest()
    previous = None
    for _ in range(2):
        response = billing_client.post(
            "/payment-notifications", content=raw,
            headers={"Content-Type": "application/json",
                     "Stripe-Signature": f"t={timestamp},v1={digest}"},
        )
        assert response.is_success, f"Signed aggregate payout rejected: HTTP {response.status_code}"
        assert pages[:2] == [None, rows[1]["id"]]
        assert _credits() == before
        with store.connection() as db:
            documents = [json.loads(doc) for doc, in db.execute("SELECT document FROM merchant_payouts")]
        assert len(documents) == 1
        evidence = documents[0]
        expected = dict(payout_id=payout_id, merchant_environment="sandbox",
                        merchant_account_id=MERCHANT_ACCOUNT_ID, destination_id=DESTINATION,
                        currency="USD", gross_cents=260000, fee_cents=7600,
                        refund_cents=5000, adjustment_cents=-400, net_cents=computed,
                        payout_cents=computed+difference, difference_cents=difference,
                        reconciliation_status=status)
        assert expected.items() <= evidence.items()
        assert sorted(evidence["purchase_ids"]) == ["purchase-A", "purchase-B"]
        assert sorted(evidence["balance_transaction_ids"]) == sorted(r["id"] for r in rows)
        if previous is not None:
            assert evidence == previous
        previous = evidence
