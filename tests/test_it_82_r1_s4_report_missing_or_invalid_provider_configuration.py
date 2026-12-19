"""IT-82R1S4. Fail closed with a safe, traceable configuration diagnostic.

Proposed contract: the response diagnostic_id correlates to an operator log
naming the affected setting. Only synthetic configuration is used.
"""
import socket

import httpx
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import _credits
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, TEST_KEY, billing_client, sandbox as configured_sandbox,
)


@pytest.fixture
def sandbox(configured_sandbox, request, monkeypatch):
    # Override the selected setting before the shared billing fixture starts UAD.
    setting, value = request.param
    if value is None:
        monkeypatch.delenv(setting)
    else:
        monkeypatch.setenv(setting, value)
    return setting, configured_sandbox


@pytest.mark.parametrize("sandbox,operation", [
    pytest.param(("UAD_PAYMENT_SUCCESS_URL", None), "checkout", id="missing-return-url"),
    pytest.param(("UAD_PAYMENT_PROVIDER_API_KEY", "sk_live_SyntheticMismatchOnly"),
                 "checkout", id="wrong-environment-key"),
    pytest.param(("UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET", None),
                 "verification", id="missing-signing-secret"),
], indirect=["sandbox"])
def test_report_missing_or_invalid_provider_configuration(
    sandbox, operation, billing_client, monkeypatch, caplog,
):
    setting, calls = sandbox
    attempted = []

    def offline(*args, **kwargs):
        attempted.append(True)
        raise AssertionError("Invalid configuration must prevent provider access")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    if operation == "checkout":
        selected = billing_client.post("/credit-quotes", json={
            **account, "package_id": "uad-credits-500",
        })
        assert selected.status_code == 201
        quote_id = selected.json()["quote_id"]
        accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
        assert accepted.status_code == 200
        response = billing_client.post(
            "/credit-checkouts", json={**account, "quote_id": quote_id},
            headers={"Idempotency-Key": "it82-unavailable"},
        )
    else:
        response = billing_client.post(
            "/payment-notifications", content=b'{"id":"private-notification-82"}',
            headers={"Stripe-Signature": "t=123,v1=private-signature-82"},
        )

    assert not attempted and not calls
    assert _credits() == ([], [])
    with CustomerValidationStore().connection() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='credit_purchases'").fetchone():
            assert db.execute("SELECT COUNT(*) FROM credit_purchases").fetchone()[0] == 0
    records = [r for phase in ("setup", "call") for r in caplog.get_records(phase)]
    logged = "\n".join(r.getMessage() + repr(vars(r)) for r in records)
    for sensitive in (TEST_KEY, "sk_live_SyntheticMismatchOnly", "whsec_IT82Synthetic",
                      "private-notification-82", "private-signature-82"):
        assert sensitive not in response.text + logged
    assert response.status_code == 503
    body = response.json()
    assert operation in str(body.get("detail", "")).lower()
    diagnostic = body.get("diagnostic_id")
    assert isinstance(diagnostic, str) and diagnostic.strip(), "Missing safe diagnostic ID"
    assert any(diagnostic in repr(vars(r)) and setting in repr(vars(r)) for r in records), (
        "Operator diagnostic must link the response ID to the affected setting"
    )
