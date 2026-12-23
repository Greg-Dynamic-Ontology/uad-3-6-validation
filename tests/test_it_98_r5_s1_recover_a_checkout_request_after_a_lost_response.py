"""IT-98R5S1. Lose the response after simulated Stripe accepts a production checkout."""
import socket
from urllib.parse import parse_qs

import httpx
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.adapters.stripe_checkout import _StripeCheckout
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_98_r4_s1_match_the_live_catalog_to_the_server import (
    ACCOUNT_ID, billing_client, sandbox as catalog,
)


@pytest.fixture
def sandbox(catalog, monkeypatch):
    transport = _StripeCheckout.transport
    attempts = []
    accepted = {}

    def respond(request):
        if request.method != "POST" or request.url.path != "/v1/checkout/sessions":
            return transport.handle_request(request)
        key = request.headers.get("Idempotency-Key")
        form = parse_qs(request.read().decode(), strict_parsing=True)
        attempts.append((key, form))
        if key in accepted:
            original, session = accepted[key]
            if form != original:
                return httpx.Response(409, json={"error": {"type": "idempotency_error"}})
            return httpx.Response(200, json=session)

        result = transport.handle_request(request)
        assert result.status_code == 200
        session = result.json()
        session["id"] = f"cs_live_IT98Lost{len(accepted) + 1}"
        session["url"] = "https://checkout.stripe.com/c/pay/" + session["id"]
        accepted[key] = (form, session)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("Simulated response loss after acceptance", request=request)
        return httpx.Response(200, json=session)

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    return attempts, accepted


def test_recover_a_checkout_request_after_a_lost_response(sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection during simulated retry")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    CycleStore().initialize()
    attempts, accepted = sandbox
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    quote = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert quote.status_code == 200

    def checkout():
        return billing_client.post(
            "/credit-checkouts", json={**account, "quote_id": quote_id},
            headers={"Idempotency-Key": "it98-r5-s1-customer-order"},
        )

    first = checkout()
    assert first.status_code == 503
    (provider_key, form), = attempts
    assert provider_key and provider_key.strip()
    purchase_id = first.json()["purchase_id"]
    assert form["client_reference_id"] == [purchase_id]
    session = accepted[provider_key][1]
    pending = _read_purchase(purchase_id)
    assert pending["status"] == "pending" and pending["checkout_id"] is None
    assert pending["accepted_quote"] == quote.json()

    retry = checkout()
    assert len(accepted) == 1, "Retry created a second payable session"
    assert retry.is_success, f"Lost checkout response was not recovered: HTTP {retry.status_code}"
    assert attempts == [(provider_key, form)] * 2
    outcome = retry.json()
    assert outcome["purchase_id"] == purchase_id
    assert outcome["checkout_id"] == session["id"]
    assert outcome["checkout_url"] == session["url"]
    assert _read_purchase(purchase_id)["checkout_id"] == session["id"]
    with CustomerValidationStore().connection() as db:
        assert db.execute("SELECT COUNT(*) FROM credit_purchases").fetchone()[0] == 1
    assert _credits() == ([], [])
