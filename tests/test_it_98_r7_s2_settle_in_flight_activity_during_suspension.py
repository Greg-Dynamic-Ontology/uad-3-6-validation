"""IT-98R7S2. Settle an existing checkout during suspension, entirely offline."""
import hmac
import json
import socket
import time
from urllib.parse import parse_qs

import httpx
import pytest
from rdflib import Namespace, RDF
from app.api import customer_validation_entry as entry
from app.services.validation_credits import recover_credit_publications, read_refund
from tests.test_it_98_r6_s1_recover_a_missed_notification_with_graphdb_unavailable import RecoveringDestination
from app.adapters.stripe_checkout import _StripeCheckout
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
@pytest.mark.parametrize("workflow", ["publication", "refund"])
def test_settle_in_flight_activity_during_suspension(sandbox, billing_client, monkeypatch, workflow):
    def offline(*args, **kwargs):
        pytest.fail("External connection attempted during simulated capture")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, calls = sandbox
    ledger = CycleStore()
    ledger.initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    checkout = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it98-r7-s2-order"},
    )
    assert checkout.status_code == 201
    purchase_id = checkout.json()["purchase_id"]
    pending = _read_purchase(purchase_id)
    assert pending["merchant_environment"] == mode == "production"
    assert pending["merchant_account_id"] == merchant
    assert pending["status"] == "pending" and _credits() == ([], [])

    headers = {"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"}
    with ledger.store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES ('operator98', 'identity98', 'Ops', '12025550124', 1)")
        db.execute("INSERT INTO entry_accounts VALUES ('ops98', 'Internal operations', 1)")
        db.execute("INSERT INTO persona_assignments VALUES ('operator98', 'financial_operator', 'ops98', 1)")
        db.execute("INSERT INTO account_permission_grants VALUES ('operator98', 'ops98', ?, 1)",
                   (f"production:merchant:{merchant}:suspend_live_sales",))
    with monkeypatch.context() as operator:
        operator.setattr(entry, "_verified_identity", lambda request: {"id": "identity98", "email_verified": True})
        suspended = billing_client.post("/live-sales/suspend", headers=headers, json={"reason": "Review batch"})
        assert suspended.is_success and suspended.json()["status"] == "suspended"
    assert _credits() == ([], [])
    (form, _), = [call for call in calls if call != "account"]
    session = {
        "object": "checkout.session", "id": pending["checkout_id"], "mode": "payment",
        "client_reference_id": form["client_reference_id"][0], "livemode": True,
        "status": "complete", "payment_status": "paid", "payment_intent": "pi_IT98Once",
        "amount_total": quote["price_cents"], "currency": quote["currency"].lower(),
        "metadata": {k[9:-1]: v[0] for k, v in form.items() if k.startswith("metadata[")},
    }
    before = ledger.available_credits(ACCOUNT_ID)
    timestamp = int(time.time())

    def notify():
        event = {
            "id": "evt_IT98Once", "object": "event", "type": "checkout.session.completed",
            "created": timestamp, "livemode": True,
            "account": merchant, "data": {"object": {**session, "payment_status": "paid"}},
        }
        raw = json.dumps(event).encode()
        stamp = str(int(time.time()))
        digest = hmac.digest(b"whsec_IT98live", stamp.encode() + b"." + raw, "sha256").hex()
        return billing_client.post(
            "https://testserver/payment-notifications", content=raw,
            headers={"Content-Type": "application/json", "Stripe-Signature": f"t={stamp},v1={digest}"},
        )

    transport = _StripeCheckout.transport
    refunds = []
    lookups = []

    def respond(request):
        assert request.url.host == "api.stripe.com"
        if request.url.path == "/v1/account":
            return transport.handle_request(request)
        if request.url.path == f"/v1/checkout/sessions/{session['id']}":
            assert request.method == "GET"
            lookups.append(session["id"])
            return httpx.Response(200, json=session)
        assert request.url.path == "/v1/refunds"
        if request.method == "POST":
            fields = parse_qs(request.content.decode())
            assert fields["payment_intent"] == [session["payment_intent"]]
            assert fields["amount"] == ["4200"]
            reference = fields["metadata[uad_refund_key]"][0]
            assert reference == request.headers["Idempotency-Key"]
            refunds.append(dict(object="refund", id="re_IT98Suspended", livemode=True,
                                status="pending", amount=4200, currency="usd",
                                payment_intent=session["payment_intent"],
                                metadata={"uad_refund_key": reference}))
            return httpx.Response(200, json=refunds[-1])
        assert request.method == "GET" and request.url.params["payment_intent"] == session["payment_intent"]
        return httpx.Response(200, json={"object": "list", "has_more": False,
                                         "data": [dict(refunds[0], status="succeeded")]})

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))

    def reconcile():
        return billing_client.post(f"/credit-purchases/{purchase_id}/reconcile", json=account, headers=headers)

    first, second = (reconcile, notify) if workflow == "publication" else (notify, reconcile)
    assert first().is_success
    issued = _credits()
    assert _read_purchase(purchase_id)["status"] == "paid"
    (lot, owner, payment, quantity), = issued[0]
    assert (owner, payment, quantity) == (ACCOUNT_ID, session["payment_intent"], 500)
    assert len(issued[1]) == 1
    assert second().is_success and notify().is_success
    assert _credits() == issued and ledger.available_credits(ACCOUNT_ID) == before + 500
    if workflow == "publication":
        assert lookups == [session["id"]]
        destination = RecoveringDestination()
        destination.available = True
        options = dict(store=ledger.store, destination=destination, customer_account_id=ACCOUNT_ID,
                       operator_id="urn:uad:test:publisher",
                       authorize=lambda actor, owner: actor == "urn:uad:test:publisher" and owner == ACCOUNT_ID)
        assert recover_credit_publications(**options)["synchronized"] == 1
        assert recover_credit_publications(**options)["total"] == 0
        fin = Namespace("https://dynamicontology.com/uad36/financial#")
        grant, = destination.graph.subjects(RDF.type, fin.PurchasedCreditIssuance)
        assert str(destination.graph.value(grant, fin.lotId)) == lot
        assert _credits() == issued
    else:
        key = "refund-suspended-98"
        response = billing_client.post(
            "/credit-refunds", headers={**headers, "Idempotency-Key": key},
            json={**account, "purchase_id": purchase_id, "lot_id": lot, "quantity": 10},
        )
        assert response.status_code == 202, f"Refund during suspension returned HTTP {response.status_code}"
        assert response.json()["status"] == "held" and len(refunds) == 1
        assert ledger.available_credits(ACCOUNT_ID) == before + 490
        assert billing_client.post(f"/credit-refunds/{key}/reconcile", json=account, headers=headers).is_success
        with ledger.store.connection() as db:
            assert read_refund(db, ACCOUNT_ID, key)["status"] == "completed"
        assert ledger.available_credits(ACCOUNT_ID) == before + 490 and len(refunds) == 1
    assert len([call for call in calls if call != "account"]) == 1
