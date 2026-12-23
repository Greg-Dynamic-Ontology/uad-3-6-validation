"""IT-98R6S2. Reconcile a held refund using synthetic production-mode Stripe evidence."""
import hashlib
import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.adapters.stripe_checkout import _StripeCheckout
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation_credits import read_refund, request_credit_refund
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import USER_ID
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import ACCOUNT_ID, billing_client, sandbox


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
@pytest.mark.parametrize("outcome,status,remaining,effects", [
    ("succeeded", "completed", 89, ["refund_completed"]),
    ("failed", "failed", 99, ["refund_failed", "refund_hold_released"]),
    ("pending", "held", 89, []),
], ids=["successful", "definitively-failed", "uncertain"])
def test_reconcile_a_refund_against_the_original_purchase(
    sandbox, billing_client, monkeypatch, outcome, status, remaining, effects,
):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection during refund reconciliation")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, _ = sandbox
    ledger = cycles.CycleStore()
    ledger.initialize()
    store = ledger.store
    with store.connection() as db:
        entry._initialize_purchases(db)
        entry._initialize_payment_issuances(db)
        repo = cycles.CreditRepository(db)
        for name in ("Original", "Other"):
            purchase = dict(
                purchase_id=name, payment_id=f"pi_{name}", status="paid",
                customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
                merchant_environment=mode, merchant_account_id=merchant,
                confirmed_at=cycles.now().isoformat(),
                accepted_quote=dict(quantity=100, price_cents=50000, currency="USD",
                                    package_id="uad-credits-100", catalog_version="it98"),
            )
            db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)", (name, ACCOUNT_ID, json.dumps(purchase)))
            db.execute("INSERT INTO payment_credit_issuances VALUES (?, ?, ?, ?)",
                       (mode, purchase["payment_id"], name, f"lot-{name}"))
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 100)",
                       (f"lot-{name}", ACCOUNT_ID, purchase["payment_id"]))
            repo.record(kind="purchased_credits_issued", customer_account_id=ACCOUNT_ID,
                        lot_id=f"lot-{name}", purchase_id=name, payment_id=purchase["payment_id"],
                        merchant_environment=mode, catalog_version="it98", quantity=100)
        db.execute("UPDATE cv_credit_lots SET remaining=99 WHERE lot_id='lot-Original'")
        repo.record(kind="validation_credit_consumed", customer_account_id=ACCOUNT_ID,
                    lot_id="lot-Original", validation_cycle_id="cycle-used", quantity=1)

    key = "refund-it98"
    dispatch = Mock(return_value={"refund_id": "re_IT98Original"})
    held = request_credit_refund(
        store=store, customer_account_id=ACCOUNT_ID, actor_id=USER_ID, purchase_id="Original",
        lot_id="lot-Original", quantity=10, idempotency_key=key,
        provider=SimpleNamespace(merchant_environment=mode, merchant_account_id=merchant,
                                 request_refund=dispatch),
    )
    assert held["status"] == "held" and held["amount_cents"] == 5000
    assert ledger.available_credits(ACCOUNT_ID) == 189
    unrelated = _read_purchase("Other")
    prior_history = _credits()[1]
    scope = json.dumps([mode, merchant, "pi_Original", key], separators=(",", ":"))
    reference = "uad-refund-" + hashlib.sha256(scope.encode()).hexdigest()
    transport = _StripeCheckout.transport
    lookups = []

    def respond(request):
        assert request.method == "GET" and request.url.host == "api.stripe.com"
        if request.url.path == "/v1/account":
            return transport.handle_request(request)
        if request.url.path == "/v1/charges/ch_IT98Original":
            return httpx.Response(200, json={
                "object": "charge", "id": "ch_IT98Original", "payment_intent": "pi_Original",
                "livemode": True, "amount_refunded": 0, "currency": "usd",
            })
        assert request.url.path == "/v1/refunds"
        lookups.append(request.url.params["payment_intent"])
        return httpx.Response(200, json={"object": "list", "has_more": False, "data": [{
            "object": "refund", "id": "re_IT98Original", "payment_intent": "pi_Original",
            "charge": "ch_IT98Original", "amount": 5000, "currency": "usd", "livemode": True,
            "status": outcome, "metadata": {"uad_refund_key": reference},
        }]})

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    first = None
    for _ in range(2):
        response = billing_client.post(
            f"/credit-refunds/{key}/reconcile", json={"customer_account_id": ACCOUNT_ID},
            headers={"Origin": str(billing_client.base_url).rstrip("/")},
        )
        assert response.is_success, f"Production refund reconciliation returned HTTP {response.status_code}"
        assert lookups and set(lookups) == {"pi_Original"}
        with store.connection() as db:
            refund = read_refund(db, ACCOUNT_ID, key)
        assert refund["status"] == status and refund["purchase_id"] == "Original"
        assert ledger.available_credits(ACCOUNT_ID) == remaining + 100
        lots, history = _credits()
        assert sorted(lots) == [
            ("lot-Original", ACCOUNT_ID, "pi_Original", remaining),
            ("lot-Other", ACCOUNT_ID, "pi_Other", 100),
        ]
        assert _read_purchase("Other") == unrelated
        assert history[:len(prior_history)] == prior_history
        changes = [json.loads(doc) for _, doc in history[len(prior_history):]]
        assert [event["kind"] for event in changes] == effects
        assert all(event["lot_id"] == "lot-Original" and event["quantity"] == 10 for event in changes)
        if first is None:
            first = refund, lots, history
        assert (refund, lots, history) == first
        dispatch.assert_called_once()
