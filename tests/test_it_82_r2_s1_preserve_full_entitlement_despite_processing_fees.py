"""IT-82R2S1. Late Stripe fee evidence must not change issued credits.

Proposed internal purchase field merchant_settlement. The fee is a synthetic
provider amount, independent of any rate or assumed commercial terms.
"""
import json
import socket

import httpx

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, SESSION, TEST_KEY, billing_client, sandbox,
)


def test_preserve_full_entitlement_despite_processing_fees(sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        raise AssertionError("No external network access during sandbox capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={
        **account, "package_id": "uad-credits-500",
    })
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id},
                                   headers={"Idempotency-Key": "it82-fee-order"})
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["checkout_id"] == SESSION and pending["status"] == "pending"
    assert _credits() == ([], [])
    form, = [data for kind, data, _ in sandbox if kind == "checkout"]
    session = {
        "object": "checkout.session", "id": SESSION, "mode": "payment",
        "client_reference_id": form["client_reference_id"][0],
        "livemode": False, "status": "complete", "payment_status": "paid",
        "payment_intent": "pi_IT82Fee", "amount_total": quote["price_cents"],
        "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }

    gross = quote["price_cents"]
    fee = 4321
    payment_id = session["payment_intent"]
    charge_id = "ch_IT82Fee"
    transaction = dict(object="balance_transaction", id="txn_IT82Fee", type="charge",
                       source=charge_id, currency="usd", amount=gross, fee=fee, net=gross-fee)
    original_transport = httpx.HTTPTransport.handle_request
    fee_ready = False
    observed = []

    def query(transport, request):
        assert request.method == "GET"
        assert request.url.scheme == "https" and request.url.host == "api.stripe.com"
        assert request.headers["authorization"] == "Bearer " + TEST_KEY
        if request.url.path == "/v1/account":
            return original_transport(transport, request)
        assert request.url.path == f"/v1/checkout/sessions/{SESSION}"
        result = dict(session)
        if "payment_intent.latest_charge.balance_transaction" in request.url.params.get_list("expand[]"):
            charge = dict(object="charge", id=charge_id, payment_intent=payment_id,
                          paid=True, captured=True, livemode=False, currency="usd",
                          amount=gross, amount_captured=gross,
                          balance_transaction=transaction if fee_ready else None)
            result["payment_intent"] = dict(
                object="payment_intent", id=payment_id, status="succeeded", livemode=False,
                amount=gross, amount_received=gross, currency="usd", latest_charge=charge,
            )
            observed.append(fee_ready)
        return httpx.Response(200, json=result)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", query)

    def reconcile():
        response = billing_client.post(
            f"/credit-purchases/{purchase_id}/reconcile", json=account,
            headers={"Origin": str(billing_client.base_url).rstrip("/")},
        )
        assert response.is_success, response.text
        return _read_purchase(purchase_id)

    paid = reconcile()
    assert paid["status"] == "paid" and paid["payment_id"] == payment_id
    assert not paid.get("merchant_settlement")
    issued = _credits()
    lots, history = issued
    assert len(lots) == len(history) == 1
    assert lots[0][1:] == (ACCOUNT_ID, payment_id, 500)
    assert json.loads(history[0][1])["quantity"] == quote["quantity"] == 500

    fee_ready = True
    expected = dict(payment_id=payment_id, balance_transaction_id=transaction["id"],
                    gross_cents=gross, fee_cents=fee, net_cents=gross-fee, currency="USD")
    for _ in range(2):
        updated = reconcile()
        assert updated["status"] == "paid" and updated["payment_id"] == payment_id
        assert updated["accepted_quote"] == quote
        assert _credits() == issued, "Merchant fees must not change customer entitlement"
        settlement = updated.get("merchant_settlement")
        assert settlement, "IT-82R2S1: missing merchant fee and net proceeds for paid purchase"
        assert expected.items() <= settlement.items()
        assert True in observed
    assert sum(kind == "checkout" for kind, _, _ in sandbox) == 1
