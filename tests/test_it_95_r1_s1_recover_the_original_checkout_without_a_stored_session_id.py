"""IT-95R1S1. Lose the first sandbox response after remote session creation."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
from threading import Barrier
import time
from urllib.parse import parse_qs

import httpx
from fastapi.testclient import TestClient


from app.services.customer_accounts import CustomerAccountRole
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, DESTINATION, IDENTITY_ID, MERCHANT_ACCOUNT_ID, SESSION, TEST_KEY, USER_ID, sandbox,
)


def test_recover_the_original_checkout_without_a_stored_session_id(sandbox, tmp_path, monkeypatch):
    from app import main

    path = tmp_path / "customer-validation.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": IDENTITY_ID})
    assert entry._checkout_provider is None
    store = CustomerValidationStore()
    CycleStore(store).initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, 1)",
                   (USER_ID, IDENTITY_ID, "Test administrator", "12025550123"))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)", (ACCOUNT_ID, "Test account"))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value))

    original = httpx.HTTPTransport.handle_request
    requests = []
    remote = {}
    paid = {}

    def transport(client, request):
        assert request.url.scheme == "https" and request.url.host == "api.stripe.com"
        assert request.headers["authorization"] == "Bearer " + TEST_KEY
        if request.url.path == "/v1/account":
            return original(client, request)
        if request.method == "GET":
            assert request.url.path == "/v1/checkout/sessions/" + SESSION and paid
            return httpx.Response(200, json=paid)
        assert request.method == "POST" and request.url.path == "/v1/checkout/sessions"
        key = request.headers["idempotency-key"]
        form = parse_qs(request.read().decode(), keep_blank_values=True)
        requests.append((key, form))
        if not remote:
            remote.update(original(client, request).json())
            raise httpx.ReadTimeout("Lost checkout reply", request=request)
        assert requests[-1] == requests[0]
        return httpx.Response(200, json=remote)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)
    account = {"customer_account_id": ACCOUNT_ID}
    headers = {"Idempotency-Key": "order-it95"}
    # A fresh process receives the synthetic settings again after startup consumed them.
    settings = {k: v for k, v in os.environ.items() if k.startswith(("WORKOS_", "UAD_PAYMENT_"))}
    with TestClient(main.app) as first:
        selected = first.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
        assert selected.status_code == 201, selected.text
        quote_id = selected.json()["quote_id"]
        quote = first.post(f"/credit-quotes/{quote_id}/accept", json=account).json()
        assert quote["quantity"] == 500
        body = dict(**account, quote_id=quote_id)
        lost = first.post("/credit-checkouts", json=body, headers=headers)
        assert lost.status_code == 503
        purchase_id = remote["client_reference_id"]
        assert remote["id"] == SESSION
        assert requests[0][0] == "uad-checkout-" + purchase_id
        reserved = _read_purchase(purchase_id)
        assert not reserved["checkout_id"] and not reserved["checkout_url"]
        assert _credits() == ([], [])

    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with TestClient(main.app) as restarted:
        assert restarted.app.state._configured_checkout is not None
        retry = restarted.post("/credit-checkouts", json=body, headers=headers)
        assert retry.status_code == 201, f"Original keyed checkout was not recovered: {retry.text}"
        assert len(requests) == 2 and requests[0] == requests[1]
        assert retry.json()["purchase_id"] == purchase_id
        assert retry.json()["checkout_url"] == DESTINATION
        with store.connection() as db:
            (document,), = db.execute("SELECT document FROM credit_purchases")
        linked = json.loads(document)
        assert linked["checkout_id"] == SESSION and linked["checkout_url"] == DESTINATION
        assert linked["merchant_account_id"] == MERCHANT_ACCOUNT_ID
        assert linked["merchant_environment"] == "sandbox"
        assert linked["accepted_quote"] == quote and linked["status"] == "pending"
        assert _credits() == ([], [])

        metadata = {k[9:-1]: v[0] for k, v in requests[0][1].items() if k.startswith("metadata[")}
        paid.update(remote, status="complete", payment_status="paid", payment_intent="pi_IT95",
                    metadata=metadata)
        timestamp = int(time.time())
        raw = json.dumps(dict(id="evt_IT95", object="event", type="checkout.session.completed",
                              created=timestamp, livemode=False, data={"object": paid})).encode()
        digest = hmac.new(b"whsec_IT82Synthetic", str(timestamp).encode() + b"." + raw,
                          hashlib.sha256).hexdigest()
        gate = Barrier(2, timeout=15)

        def deliver():
            gate.wait()
            return restarted.post("/payment-notifications", content=raw, headers={
                "Content-Type": "application/json", "Stripe-Signature": f"t={timestamp},v1={digest}"})

        def reconcile():
            gate.wait()
            return restarted.post(f"/credit-purchases/{purchase_id}/reconcile", json=account,
                                  headers={"Origin": str(restarted.base_url).rstrip("/")})

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(deliver), pool.submit(reconcile)]
            for future in futures:
                result = future.result(timeout=30)
                assert result.is_success, result.text

    reopened = CustomerValidationStore(path)
    assert CycleStore(reopened).available_credits(ACCOUNT_ID) == 500
    lots, history = _credits()
    (lot_id, owner, payment, remaining), = lots
    assert (owner, payment, remaining) == (ACCOUNT_ID, "pi_IT95", 500)
    (_, document), = history
    issuance = json.loads(document)
    assert issuance["kind"] == "purchased_credits_issued"
    assert (issuance["purchase_id"], issuance["lot_id"], issuance["quantity"]) == (purchase_id, lot_id, 500)
