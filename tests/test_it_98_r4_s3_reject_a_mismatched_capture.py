"""IT-98R4S3. Hold verified amount or currency discrepancies without granting credits."""
import hmac
import json
import socket
import time

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
@pytest.mark.parametrize("field,actual", [
    pytest.param("amount_cents", 209999, id="one-cent-short"),
    pytest.param("amount_cents", 210001, id="one-cent-over"),
    pytest.param("currency", "EUR", id="different-currency"),
])
def test_reject_a_mismatched_capture(sandbox, billing_client, monkeypatch, field, actual):
    def offline(*args, **kwargs):
        pytest.fail("External connection attempted during simulated capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, calls = sandbox
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it98-r4-s3-order"},
    )
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["merchant_environment"] == mode == "production"
    assert pending["merchant_account_id"] == merchant
    assert pending["status"] == "pending" and _credits() == ([], [])
    (form, _), = [call for call in calls if call != "account"]
    session = {
        "object": "checkout.session", "id": pending["checkout_id"], "mode": "payment",
        "client_reference_id": form["client_reference_id"][0], "livemode": True,
        "status": "complete", "payment_status": "paid", "payment_intent": "pi_IT98Mismatch",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }
    stored = pending["accepted_quote"]
    assert (stored["price_cents"], stored["currency"]) == (210000, "USD")
    if field == "amount_cents":
        expected = stored["price_cents"]
        session["amount_total"] = actual
    else:
        expected = stored["currency"]
        session["currency"] = actual.lower()

    timestamp = int(time.time())
    event = {
        "id": "evt_IT98Mismatch", "object": "event", "type": "checkout.session.completed",
        "created": timestamp, "livemode": True, "account": merchant, "data": {"object": session},
    }
    raw = json.dumps(event).encode()
    digest = hmac.digest(b"whsec_IT98live", str(timestamp).encode() + b"." + raw, "sha256").hex()
    response = billing_client.post(
        "https://testserver/payment-notifications", content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": f"t={timestamp},v1={digest}"},
    )
    assert response.status_code == 202
    assert _read_purchase(purchase_id) == pending
    assert _credits() == ([], [])
    with CustomerValidationStore().connection() as db:
        row, = db.execute("SELECT document FROM payment_reconciliation_cases").fetchall()
        case = json.loads(row[0])
    assert case["status"] == "held_for_reconciliation"
    assert case["reconciliation_id"] == response.json()["reconciliation_id"]
    assert case["recorded_purchase_id"] == purchase_id
    assert case["payment_id"] == session["payment_intent"]
    assert case["event_id"] == event["id"]
    assert case["discrepancies"] == [{"field": field, "expected": expected, "actual": actual}]
