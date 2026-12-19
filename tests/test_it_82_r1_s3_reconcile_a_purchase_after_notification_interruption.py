"""IT-82R1S3. Recover a paid Stripe sandbox checkout offline without notification."""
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


def test_reconcile_a_purchase_after_notification_interruption(sandbox, billing_client, monkeypatch):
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
                                   headers={"Idempotency-Key": "it82-recovery-order"})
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
        "payment_intent": "pi_IT82Recovery", "amount_total": quote["price_cents"],
        "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }

    # No webhook or browser return. Only read-only Stripe requests are permitted.
    original_transport = httpx.HTTPTransport.handle_request
    requests = []
    session_path = f"/v1/checkout/sessions/{SESSION}"

    def query(transport, request):
        requests.append((request.method, request.url.path))
        assert request.method == "GET"
        assert request.url.scheme == "https" and request.url.host == "api.stripe.com"
        assert request.url.port in (None, 443)
        assert request.headers["authorization"] == "Bearer " + TEST_KEY
        if request.url.path == "/v1/account":
            return original_transport(transport, request)
        assert request.url.path == session_path
        return httpx.Response(200, json=session)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", query)
    recovered = None
    for _ in range(2):
        response = billing_client.post(
            f"/credit-purchases/{purchase_id}/reconcile", json=account,
            headers={"Origin": str(billing_client.base_url).rstrip("/")},
        )
        assert response.is_success, (
            f"IT-82R1S3: configured sandbox checkout recovery returned HTTP {response.status_code}"
        )
        assert ("GET", session_path) in requests
        assert all(method == "GET" for method, _ in requests)
        assert sum(kind == "checkout" for kind, _, _ in sandbox) == 1
        paid = _read_purchase(purchase_id)
        assert paid["status"] == "paid" and paid["checkout_id"] == SESSION
        assert paid["payment_id"] == session["payment_intent"]
        assert paid["accepted_quote"] == quote
        lots, history = _credits()
        assert len(lots) == len(history) == 1
        lot_id, owner, payment, remaining = lots[0]
        assert (owner, payment, remaining) == (ACCOUNT_ID, paid["payment_id"], 500)
        issuance = json.loads(history[0][1])
        assert issuance["kind"] == "purchased_credits_issued"
        assert issuance["purchase_id"] == purchase_id and issuance["lot_id"] == lot_id
        assert issuance["payment_id"] == payment and issuance["quantity"] == quote["quantity"]
        if recovered is None:
            recovered = (paid, lots, history)
        assert (paid, lots, history) == recovered
