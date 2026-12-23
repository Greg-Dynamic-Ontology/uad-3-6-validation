"""IT-98R2S1. Exercise checkout readiness with isolated production-mode settings."""
import socket

import httpx
import pytest

from app.adapters.stripe_checkout import _StripeCheckout
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import _credits
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, billing_client,
)

KEY = "UAD_PAYMENT_PROVIDER_API_KEY"
SECRET = "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET"
MERCHANT = "UAD_PAYMENT_MERCHANT_ACCOUNT_ID"


@pytest.fixture
def sandbox(request, monkeypatch):
    problem, setting = request.param
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.delenv("UAD_PAYMENT_PAYOUT_DESTINATION_ID", raising=False)
    settings = {
        "UAD_PAYMENT_PROVIDER": "stripe",
        "UAD_PAYMENT_ENVIRONMENT": "production",
        MERCHANT: "acct_IT98Approved",
        KEY: "sk_live_dummyIT98Readiness",
        SECRET: "whsec_IT98Readiness",
        "UAD_PAYMENT_SUCCESS_URL": "https://uad.example.test/payment/return",
        "UAD_PAYMENT_CANCEL_URL": "https://uad.example.test/payment/cancel",
    }
    if problem in ("missing-key", "missing-secret"):
        settings[setting] = ""
    elif problem == "sandbox-key":
        settings[KEY] = "sk_test_dummyIT98Readiness"
    for name, value in settings.items():
        if value:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)

    def no_prompt(*args, **kwargs):
        pytest.fail("Missing credentials must not prompt an operator")

    monkeypatch.setattr("builtins.input", no_prompt)
    monkeypatch.setattr("getpass.getpass", no_prompt)
    attempts = []

    def respond(req):
        assert req.url.host == "api.stripe.com"
        attempts.append((req.method, req.url.path))
        if attempts[-1] == ("GET", "/v1/account"):
            return httpx.Response(200, json={
                "object": "account",
                "id": "acct_IT98Other" if problem == "other-merchant" else settings[MERCHANT],
                "charges_enabled": problem != "unverified-merchant",
            })
        return httpx.Response(403, json={"error": {"message": "Blocked by test"}})

    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    return problem, setting, attempts


@pytest.mark.parametrize("sandbox", [
    pytest.param(("missing-key", KEY), id="missing-key"),
    pytest.param(("sandbox-key", KEY), id="sandbox-key"),
    pytest.param(("other-merchant", MERCHANT), id="other-merchant"),
    pytest.param(("missing-secret", SECRET), id="missing-secret"),
    pytest.param(("unverified-merchant", MERCHANT), id="unverified-merchant"),
], indirect=True)
def test_fail_closed_without_disrupting_unrelated_work(sandbox, billing_client, monkeypatch, caplog):
    problem, setting, attempts = sandbox

    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    cycles = CycleStore()
    cycles.initialize()
    with cycles.store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   ("validator98", "validator98-id", "Test Validator", "12025550124", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)",
                   (ACCOUNT_ID, "validator98"))
        db.execute("INSERT INTO account_validation_cycles VALUES (?, ?, ?)",
                   ("existing-report", ACCOUNT_ID, "passed-and-closed"))
    before = _credits()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    response = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it98-readiness"},
    )
    assert _credits() == before
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": "validator98-id", "email_verified": True})
    history = billing_client.get("/validation-cycles", params=account)
    assert history.status_code == 200
    assert history.json()["cycles"] == [
        {"validation_cycle_id": "existing-report", "state": "passed-and-closed"}
    ]
    assert all(attempt == ("GET", "/v1/account") for attempt in attempts), attempts
    if problem in ("other-merchant", "unverified-merchant"):
        assert attempts, "Merchant readiness must be checked"
    assert response.status_code == 503
    assert "checkout_url" not in response.json()
    diagnostic = response.json()["diagnostic_id"]
    assert diagnostic and setting not in response.text
    records = [r for phase in ("setup", "call") for r in caplog.get_records(phase)]
    logged = "\n".join(repr(vars(r)) for r in records)
    assert any(diagnostic in repr(vars(r)) and setting in repr(vars(r))
               for r in records if r.name == "uad.payments"), f"Missing operator diagnostic for {setting}"
    for sensitive in ("sk_live_dummyIT98Readiness", "sk_test_dummyIT98Readiness", "whsec_IT98Readiness"):
        assert sensitive not in response.text + logged

