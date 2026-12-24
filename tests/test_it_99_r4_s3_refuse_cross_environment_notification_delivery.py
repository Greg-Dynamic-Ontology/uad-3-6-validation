"""A valid synthetic Stripe notification must be rejected by the other deployment."""
import hmac
import json
import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from app.adapters.customer_validation_store import CustomerValidationStore
from app.adapters.stripe_checkout import StripeProductionCheckout, StripeSandboxCheckout
from app.core.service_credentials import MERCHANT_SETTING, SIGNING_SECRET
from app.railway_routing import create_router
from app.services.account_cycle_validation import CycleStore
from tests.test_it_99_r4_s2_deliver_signed_events_directly_to_the_intended_listener import (
    billing_client, sandbox, stripe_fixture,
)


def snapshot(store):
    with store.connection() as db:
        return tuple(db.iterdump())


@pytest.mark.parametrize("stripe_fixture", ["sandbox", "production"], indirect=True,
                         ids=["production-to-qa", "qa-to-production"])
def test_refuse_cross_environment_notification_delivery(sandbox, billing_client, tmp_path, monkeypatch):
    target_mode, _, _, _, target_secret = sandbox
    live = target_mode == "sandbox"
    source_mode = "production" if live else "sandbox"
    source_base, target_base = ("/uad", "/uad-qa") if live else ("/uad-qa", "/uad")
    secret = "whsec_synthetic_" + source_mode
    assert secret.encode() != target_secret
    merchant = "acct_synthetic_" + source_mode
    adapter = StripeProductionCheckout if live else StripeSandboxCheckout
    source = adapter({SIGNING_SECRET: secret, MERCHANT_SETTING: merchant},
                     "https://example.test/return", "https://example.test/cancel")
    session = dict(object="checkout.session", id="cs_live_order" if live else "cs_test_order",
                   mode="payment", client_reference_id="order", livemode=live,
                   status="complete", payment_status="paid", payment_intent="pi_order",
                   amount_total=210000, currency="usd", metadata={})
    stamp = int(time.time())
    event = dict(id="evt_order", object="event", type="checkout.session.completed",
                 created=stamp, livemode=live, account=merchant, data={"object": session})
    raw = json.dumps(event, indent=2).encode()
    digest = hmac.digest(secret.encode(), str(stamp).encode() + b"." + raw, "sha256").hex()
    signature = f"t={stamp},v1={digest}"
    # Positive control rules out a malformed event or invalid source signature.
    verified = source.verify_notification(raw_body=raw, signature=signature)
    assert verified["merchant_environment"] == source_mode
    assert verified["status"] == "captured"

    stores = {source_base: CustomerValidationStore(tmp_path / "source.sqlite3"),
              target_base: CustomerValidationStore()}
    for store in stores.values():
        CycleStore(store).initialize()
    before = {base: snapshot(store) for base, store in stores.items()}
    target = billing_client.app.state._configured_checkout
    assert target.merchant_environment == target_mode
    verify = Mock(wraps=target.verify_notification)
    monkeypatch.setattr(target, "verify_notification", verify)

    async def wrong_listener(scope, receive, send):
        pytest.fail("The notification was routed back to its source")

    gateway = create_router(production=wrong_listener if live else billing_client.app,
                            qa=billing_client.app if live else wrong_listener,
                            website=PlainTextResponse("Wrong service", status_code=421))
    client = TestClient(gateway, base_url="https://dynamicontology.com", follow_redirects=False)
    client.app_state.update(billing_client.app_state)
    response = client.post(target_base + "/payment-notifications", content=raw,
                           headers={"Content-Type": "application/json", "Stripe-Signature": signature})
    verify.assert_called_once_with(raw_body=raw, signature=signature)
    assert response.status_code in (400, 401, 403)
    assert "location" not in response.headers
    assert {base: snapshot(store) for base, store in stores.items()} == before