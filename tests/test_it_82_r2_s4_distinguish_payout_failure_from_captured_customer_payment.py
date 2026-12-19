"""IT-82R2S4. A delayed or failed automatic payout cannot reverse a paid purchase.

Proposed merchant_payouts evidence retains provider status, an investigation
reference and the changed arrival date or failure code for reconciliation.
"""
import hashlib
import hmac
import json
import socket
import time

import httpx
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore

from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, MERCHANT_ACCOUNT_ID, SESSION, billing_client, sandbox as configured_sandbox,
)


DESTINATION = "ba_IT82Approved"


@pytest.fixture
def sandbox(configured_sandbox, monkeypatch):
    monkeypatch.setenv("UAD_PAYMENT_PAYOUT_DESTINATION_ID", DESTINATION)
    original = httpx.HTTPTransport.handle_request
    writes = []

    def respond(transport, request):
        if request.method != "GET":
            writes.append(request.url.path)
        result = original(transport, request)
        if request.url.path != "/v1/account":
            return result
        bank = dict(object="bank_account", id=DESTINATION, currency="usd",
                    default_for_currency=True, status="verified")
        return httpx.Response(200, json={
            **result.json(), "payouts_enabled": True, "default_currency": "usd",
            "external_accounts": {"object": "list", "data": [bank], "has_more": False},
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    return configured_sandbox, writes


@pytest.mark.parametrize("kind,status", [("payout.updated", "pending"), ("payout.failed", "failed")],
                         ids=["delayed", "failed"])
def test_distinguish_payout_failure_from_captured_customer_payment(
    sandbox, billing_client, monkeypatch, kind, status,
):
    calls, writes = sandbox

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
                                   headers={"Idempotency-Key": "it82-payout-order"})
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["checkout_id"] == SESSION and pending["status"] == "pending"
    assert _credits() == ([], [])
    form, = [data for kind, data, _ in calls if kind == "checkout"]
    session = {
        "object": "checkout.session", "id": SESSION, "mode": "payment",
        "client_reference_id": form["client_reference_id"][0],
        "livemode": False, "status": "complete", "payment_status": "paid",
        "payment_intent": "pi_IT82Capture", "amount_total": quote["price_cents"],
        "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }

    timestamp = int(time.time())

    def notify(event_id, event_type, data):
        raw = json.dumps(dict(id=event_id, object="event", type=event_type,
                              created=timestamp, livemode=False, data=data)).encode()
        digest = hmac.new(b"whsec_IT82Synthetic", str(timestamp).encode() + b"." + raw,
                          hashlib.sha256).hexdigest()
        return billing_client.post(
            "/payment-notifications", content=raw,
            headers={"Content-Type": "application/json",
                     "Stripe-Signature": f"t={timestamp},v1={digest}"},
        )

    capture = notify("evt_IT82Paid", "checkout.session.completed", {"object": session})
    assert capture.is_success, capture.text
    paid = _read_purchase(purchase_id)
    assert paid["status"] == "paid" and paid["payment_id"] == session["payment_intent"]
    issued = _credits()
    assert len(issued[0]) == len(issued[1]) == 1
    assert issued[0][0][-1] == quote["quantity"] == 500

    payout = dict(object="payout", id="po_IT82Problem", automatic=True, livemode=False,
                  destination=DESTINATION, currency="usd", amount=205679, status=status,
                  arrival_date=timestamp + 4 * 86400)
    data = {"object": payout}
    if status == "pending":
        data["previous_attributes"] = {"arrival_date": timestamp + 86400}
    else:
        payout["failure_code"] = "account_closed"

    previous = None
    for _ in range(2):
        response = notify("evt_IT82Problem", kind, data)
        assert writes == ["/v1/checkout/sessions"]
        assert _read_purchase(purchase_id) == paid and _credits() == issued
        assert response.is_success, f"Signed {kind} rejected: HTTP {response.status_code}"
        with CustomerValidationStore().connection() as db:
            documents = [json.loads(doc) for doc, in db.execute("SELECT document FROM merchant_payouts")]
        assert len(documents) == 1
        evidence = documents[0]
        expected = dict(payout_id=payout["id"], event_id="evt_IT82Problem",
                        merchant_environment="sandbox", merchant_account_id=MERCHANT_ACCOUNT_ID,
                        destination_id=DESTINATION, currency="USD", payout_cents=payout["amount"],
                        payout_status=status, reconciliation_status="needs_review")
        assert expected.items() <= evidence.items()
        if status == "pending":
            assert evidence["arrival_date"] == payout["arrival_date"]
        else:
            assert evidence["failure_code"] == payout["failure_code"]
        if previous is not None:
            assert evidence == previous
        previous = evidence
