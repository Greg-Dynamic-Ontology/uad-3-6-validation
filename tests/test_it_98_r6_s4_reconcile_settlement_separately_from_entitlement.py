"""IT-98R6S4. Synthetic production payouts must never alter purchased credits."""
import hmac
import json
import socket
import time

import httpx
import pytest

from app.adapters.stripe_checkout import _StripeCheckout
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore, CreditRepository
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
@pytest.mark.parametrize("status,event_type,difference", [
    ("paid", "payout.reconciliation_completed", 0),
    ("paid", "payout.reconciliation_completed", -100),
    ("pending", "payout.updated", 0),
    ("failed", "payout.failed", 0),
], ids=["balanced", "short", "pending", "failed"])
def test_reconcile_settlement_separately_from_entitlement(
    sandbox, billing_client, monkeypatch, status, event_type, difference,
):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection during simulated payout")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, _ = sandbox
    ledger = CycleStore()
    ledger.initialize()
    destination = "ba_IT98Finance"
    payout_id = "po_IT98Batch"
    arrangement = dict(provider="stripe", status="confirmed", destination_id=destination,
                       currency="USD", merchant_environment=mode, merchant_account_id=merchant)
    settlement = dict(payment_id="pi_IT98Batch", charge_id="ch_IT98Batch",
                      balance_transaction_id="txn_charge", gross_cents=50000,
                      fee_cents=1500, net_cents=48500, currency="USD")
    purchase = dict(purchase_id="order98", customer_account_id=ACCOUNT_ID, status="paid",
                    merchant_environment=mode, merchant_account_id=merchant,
                    payment_id=settlement["payment_id"], merchant_settlement=settlement)
    with ledger.store.connection() as db:
        entry._initialize_purchases(db)
        entry._initialize_payment_issuances(db)
        db.execute("""CREATE TABLE IF NOT EXISTS merchant_payout_arrangements (
            environment TEXT NOT NULL, merchant TEXT NOT NULL, document TEXT NOT NULL,
            PRIMARY KEY (environment, merchant))""")
        db.execute("INSERT INTO merchant_payout_arrangements VALUES (?, ?, ?)",
                   (mode, merchant, json.dumps(arrangement)))
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   ("order98", ACCOUNT_ID, json.dumps(purchase)))
        db.execute("INSERT INTO payment_credit_issuances VALUES (?, ?, ?, ?)",
                   (mode, purchase["payment_id"], "order98", "lot98"))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 100)",
                   ("lot98", ACCOUNT_ID, purchase["payment_id"]))
        CreditRepository(db).record(kind="purchased_credits_issued", customer_account_id=ACCOUNT_ID,
                                    purchase_id="order98", payment_id=purchase["payment_id"],
                                    lot_id="lot98", merchant_environment=mode, quantity=100)
    before = _credits()
    assert ledger.available_credits(ACCOUNT_ID) == 100
    rows = [
        dict(object="balance_transaction", id="txn_" + kind, type=kind, source=source,
             currency="usd", amount=amount, fee=fee, net=amount-fee)
        for kind, source, amount, fee in [
            ("charge", "ch_IT98Batch", 50000, 1500),
            ("refund", "re_IT98Batch", -5000, 0),
            ("adjustment", "dp_IT98Batch", -400, 0),
        ]
    ]
    transport = _StripeCheckout.transport

    def respond(request):
        assert request.method == "GET" and request.url.host == "api.stripe.com"
        if request.url.path == "/v1/account":
            return transport.handle_request(request)
        assert request.url.path == "/v1/balance_transactions"
        assert request.url.params["payout"] == payout_id
        return httpx.Response(200, json=dict(object="list", data=rows, has_more=False))

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    timestamp = int(time.time())
    payout = dict(object="payout", id=payout_id, livemode=True, automatic=True,
                  destination=destination, currency="usd", amount=43100+difference, status=status)
    data = {"object": payout}
    if status == "paid":
        payout["reconciliation_status"] = "completed"
    elif status == "pending":
        payout["arrival_date"] = timestamp + 172800
        data["previous_attributes"] = {"arrival_date": timestamp + 86400}
    else:
        payout["failure_code"] = "account_closed"
    raw = json.dumps(dict(object="event", id="evt_IT98Batch", account=merchant, livemode=True,
                          type=event_type, created=timestamp, data=data)).encode()
    signature = hmac.digest(b"whsec_IT98live", str(timestamp).encode() + b"." + raw, "sha256").hex()
    response = billing_client.post(
        "/payment-notifications", content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": f"t={timestamp},v1={signature}"},
    )
    assert _credits() == before and ledger.available_credits(ACCOUNT_ID) == 100
    assert _read_purchase("order98") == purchase
    assert response.is_success, f"Signed {event_type} rejected with HTTP {response.status_code}"
    with ledger.store.connection() as db:
        (document,), = db.execute(
            "SELECT document FROM merchant_payouts WHERE environment=? AND merchant=? AND payout_id=?",
            (mode, merchant, payout_id),
        ).fetchall()
    evidence = json.loads(document)
    assert evidence["payout_status"] == status
    assert evidence["currency"] == "USD" and evidence["payout_cents"] == payout["amount"]
    if status != "paid":
        assert evidence["reconciliation_status"] != "reconciled"
        return
    expected = dict(gross_cents=50000, fee_cents=1500, refund_cents=5000,
                    adjustment_cents=-400, net_cents=43100, difference_cents=difference,
                    reconciliation_status="needs_review" if difference else "reconciled",
                    purchase_ids=["order98"])
    assert expected.items() <= evidence.items()
    assert sorted(evidence["balance_transaction_ids"]) == sorted(row["id"] for row in rows)
