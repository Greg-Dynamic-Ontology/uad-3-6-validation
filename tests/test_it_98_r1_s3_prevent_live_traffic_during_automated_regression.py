"""IT-98R1S3. A pytest run must stop live Stripe traffic before transmission."""
import json
import socket

import httpcore
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, billing_client,
)


@pytest.fixture
def sandbox(monkeypatch):
    """Supply synthetic live settings before startup, without a simulated Stripe adapter."""
    attempts = []

    def intercept(pool, request):
        attempts.append(request.method)
        raise RuntimeError("Test stopped provider request before network access")

    # Keep HTTPX's real transport in place. Trap requests before DNS or connection.
    monkeypatch.setattr(httpcore.ConnectionPool, "handle_request", intercept)
    for name, value in {
        "PROVIDER": "stripe", "ENVIRONMENT": "production",
        "MERCHANT_ACCOUNT_ID": "acct_IT98Regression",
        "PROVIDER_API_KEY": "sk_live_dummyIT98Regression",
        "NOTIFICATION_SIGNING_SECRET": "whsec_IT98Regression",
        "SUCCESS_URL": "https://uad.example.test/payment/return",
        "CANCEL_URL": "https://uad.example.test/payment/cancel",
    }.items():
        monkeypatch.setenv("UAD_PAYMENT_" + name, value)
    return attempts


def test_prevent_live_traffic_during_automated_regression(sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected network access during regression")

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
    response = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it98-r1-s3-regression"},
    )
    assert not sandbox, f"Live request reached the network transport during regression: {sandbox}"
    assert response.status_code == 503
    assert "checkout_url" not in response.json()
    with CustomerValidationStore().connection() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "production_verification_reports" in tables:
            assert not db.execute("SELECT 1 FROM production_verification_reports").fetchone()
        if "credit_purchases" in tables:
            for row in db.execute("SELECT document FROM credit_purchases"):
                purchase = json.loads(row[0])
                assert not purchase.get("checkout_id")
                evidence = purchase.get("readiness_evidence") or {}
                assert not evidence.get("production_capture_verified")
                assert not evidence.get("production_ready")
