"""IT-98R1S2. Signed synthetic Stripe events against an isolated production-mode order."""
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
@pytest.mark.parametrize("field", ["merchant_environment", "merchant_account_id", "purchase_id"])
def test_it_98_r1_s2_reject_inconsistent_provider_evidence(
    sandbox, billing_client, field, monkeypatch, caplog,
):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, calls = sandbox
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
    checkout = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it98-r1-s2-order"},
    )
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["status"] == "pending" and pending["merchant_environment"] == mode == "production"
    assert pending["merchant_account_id"] == merchant
    assert _credits() == ([], [])
    (form, _), = [call for call in calls if call != "account"]
    live = field != "merchant_environment"
    email = "private-it98@example.test"
    session = {
        "object": "checkout.session", "mode": "payment", "livemode": live,
        "id": pending["checkout_id"] if live else "cs_test_IT98Synthetic",
        "client_reference_id": "other-order-it98" if field == "purchase_id" else purchase_id,
        "payment_intent": "pi_IT98Mismatch", "status": "complete", "payment_status": "paid",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
        "customer_details": {"email": email},
    }
    timestamp = int(time.time())
    event = {
        "id": "evt_IT98Mismatch", "type": "checkout.session.completed", "object": "event",
        "account": "acct_IT98Other" if field == "merchant_account_id" else merchant,
        "created": timestamp, "livemode": live, "data": {"object": session},
    }
    raw = json.dumps(event).encode()
    secret = "whsec_IT98live"
    digest = hmac.digest(secret.encode(), str(timestamp).encode() + b"." + raw, "sha256").hex()
    response = billing_client.post("/payment-notifications", content=raw, headers={
        "Content-Type": "application/json", "Stripe-Signature": f"t={timestamp},v1={digest}",
    })
    assert _read_purchase(purchase_id)["status"] == "pending"
    assert _credits() == ([], [])
    with CustomerValidationStore().connection() as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='payment_reconciliation_cases'"
        ).fetchone()
        cases = [json.loads(row[0]) for row in db.execute(
            "SELECT document FROM payment_reconciliation_cases"
        )] if exists else []
    for sensitive in (email, secret, digest, "sk_live_dummyIT98"):
        assert sensitive not in json.dumps(cases) + response.text + caplog.text
    assert cases, f"No review case for {field} mismatch (HTTP {response.status_code})"
    case, = cases
    assert case["status"] == "held_for_reconciliation"
    assert case["event_id"] == event["id"]
    assert field in {item["field"] for item in case["discrepancies"]}
