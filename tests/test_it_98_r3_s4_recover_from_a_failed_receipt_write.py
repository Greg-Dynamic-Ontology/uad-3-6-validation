"""IT-98R3S4. Fail the last purchase write and retry the same signed Stripe event."""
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
def test_recover_from_a_failed_receipt_write(sandbox, billing_client, monkeypatch, tmp_path):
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
        headers={"Idempotency-Key": "it98-r3-s4-order"},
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
        "status": "complete", "payment_status": "paid", "payment_intent": "pi_IT98Recovery",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }
    timestamp = int(time.time())

    raw = json.dumps({
        "id": "evt_IT98Recovery", "object": "event", "type": "checkout.session.completed",
        "created": timestamp, "livemode": True, "account": merchant, "data": {"object": session},
    }).encode()

    def deliver():
        stamp = str(int(time.time()))
        digest = hmac.digest(b"whsec_IT98live", stamp.encode() + b"." + raw, "sha256").hex()
        return billing_client.post(
            "https://testserver/payment-notifications", content=raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": f"t={stamp},v1={digest}"},
        )

    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    # Observe the HTTP error a webhook sender receives, even for an unhandled DB exception.
    monkeypatch.setattr(billing_client._transport, "raise_server_exceptions", False)
    with store.connection() as db:
        # Abort after the claim, lot and history inserts, before the purchase becomes paid.
        db.execute("""
            CREATE TRIGGER it98_fail_receipt BEFORE UPDATE OF document ON credit_purchases
            WHEN json_extract(NEW.document, '$.status') = 'paid'
            BEGIN SELECT RAISE(ABORT, 'simulated receipt write failure'); END
        """)
    try:
        failed = deliver()
        assert 500 <= failed.status_code < 600
        assert _read_purchase(purchase_id) == pending
        assert _credits() == ([], [])
        with store.connection() as db:
            # First-time creation of the issuance table can itself roll back.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='payment_credit_issuances'").fetchone():
                assert db.execute("SELECT COUNT(*) FROM payment_credit_issuances").fetchone()[0] == 0
    finally:
        with store.connection() as db:
            db.execute("DROP TRIGGER it98_fail_receipt")

    original = None
    for _ in range(2):
        response = deliver()
        assert response.is_success, f"Retry after recovery returned HTTP {response.status_code}"
        with store.connection() as db:
            claims = db.execute("SELECT purchase_id, payment_id, lot_id FROM payment_credit_issuances").fetchall()
        assert len(claims) == 1
        paid = _read_purchase(purchase_id)
        assert paid["status"] == "paid" and paid["payment_id"] == session["payment_intent"]
        assert paid["accepted_quote"] == quote
        lots, history = _credits()
        assert len(lots) == len(history) == 1
        lot_id, owner, payment, remaining = lots[0]
        assert (owner, payment, remaining) == (ACCOUNT_ID, session["payment_intent"], 500)
        assert tuple(claims[0]) == (purchase_id, payment, lot_id)
        issuance = json.loads(history[0][1])
        assert issuance["kind"] == "purchased_credits_issued"
        assert issuance["purchase_id"] == purchase_id and issuance["lot_id"] == lot_id
        assert issuance["payment_id"] == payment and issuance["quantity"] == quote["quantity"]
        if original is None:
            original = (paid, lots, history)
        assert (paid, lots, history) == original
