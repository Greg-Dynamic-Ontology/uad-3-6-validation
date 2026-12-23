"""IT-98R7S3. Denied attempts to resume production sales must leave a durable audit."""
import json
import socket
from datetime import datetime, timezone

import httpx
import pytest

from app.adapters.stripe_checkout import _StripeCheckout
from app.api import customer_validation_entry as entry
from app.core.service_credentials import SIGNING_SECRET, ServiceCredentials
from app.services.account_cycle_validation import CycleStore
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import IDENTITY_ID
from tests.test_it_98_r4_s1_match_the_live_catalog_to_the_server import (
    ACCOUNT_ID, PRICE_IDS, billing_client, sandbox,
)


@pytest.mark.parametrize("condition", ["no-grant", "merchant", "catalog", "webhook"])
def test_prevent_unsafe_resumption(condition, sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection during simulated resumption")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    sessions, prices = sandbox
    provider = billing_client.app.state._configured_checkout
    merchant = provider.merchant_account_id
    assert provider.merchant_environment == "production"
    ledger = CycleStore()
    ledger.initialize()
    identity = {"id": IDENTITY_ID, "email_verified": True}
    monkeypatch.setattr(entry, "_verified_identity", lambda request: dict(identity))
    with ledger.store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES ('operator98', 'identity98', 'Ops', '12025550124', 1)")
        db.execute("INSERT INTO entry_accounts VALUES ('ops98', 'Internal operations', 1)")
        db.execute("INSERT INTO persona_assignments VALUES ('operator98', 'financial_operator', 'ops98', 1)")
        db.execute("INSERT INTO account_permission_grants VALUES ('operator98', 'ops98', ?, 1)",
                   (f"production:merchant:{merchant}:suspend_live_sales",))
        if condition != "no-grant":
            db.execute("INSERT INTO account_permission_grants VALUES ('operator98', 'ops98', ?, 1)",
                       (f"production:merchant:{merchant}:resume_live_sales",))

    account = {"customer_account_id": ACCOUNT_ID}
    headers = {"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote = selected.json()["quote_id"]
    assert billing_client.post(f"/credit-quotes/{quote}/accept", json=account).is_success
    identity["id"] = "identity98"
    suspended = billing_client.post("/live-sales/suspend", headers=headers, json={"reason": "Review sales"})
    assert suspended.is_success and suspended.json()["status"] == "suspended"

    transport = _StripeCheckout.transport

    def wrong_merchant(request):
        if request.url.path == "/v1/account":
            return httpx.Response(200, json={"object": "account", "id": "acct_Other", "charges_enabled": True})
        return transport.handle_request(request)

    reason = "Review completed"
    with monkeypatch.context() as defect:
        if condition == "merchant":
            defect.setattr(_StripeCheckout, "transport", httpx.MockTransport(wrong_merchant))
        elif condition == "catalog":
            # A different package from the customer's quote must also pass review.
            defect.setitem(prices[PRICE_IDS["uad-credits-1000"]], "active", False)
        elif condition == "webhook":
            unsigned = ServiceCredentials({**provider._credentials._values, SIGNING_SECRET: ""})
            defect.setattr(provider, "_credentials", unsigned)
            defect.setenv("UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET", "")
        start = datetime.now(timezone.utc)
        response = billing_client.post("/live-sales/resume", headers=headers, json={"reason": reason})
        end = datetime.now(timezone.utc)

    identity["id"] = IDENTITY_ID
    checkout = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote},
                                   headers={**headers, "Idempotency-Key": "still-suspended"})
    assert checkout.status_code == 409 and checkout.json()["detail"]["code"] == "live_sales_suspended"
    assert not sessions
    expected = {403} if condition == "no-grant" else {409, 503}
    assert response.status_code in expected, f"{condition}: resume returned HTTP {response.status_code}"
    with ledger.store.connection() as db:
        original, denied = [json.loads(row[0]) for row in db.execute(
            "SELECT document FROM live_sales_audit ORDER BY transition_id"
        )]
    assert original["new_state"] == "suspended"
    assert dict(merchant_environment="production", merchant_account_id=merchant,
                actor_id="operator98", reason=reason, action="resume", outcome="denied",
                previous_state="suspended", new_state="suspended").items() <= denied.items()
    # A generic refusal must not mask a missed readiness check.
    expected_blocker = {
        "no-grant": "permission_denied",
        "merchant": "merchant_unverified",
        "catalog": "catalog_unverified",
        "webhook": "webhook_unverified",
    }[condition]
    assert denied["blocker"] == expected_blocker
    assert start <= datetime.fromisoformat(denied["recorded_at"]) <= end
