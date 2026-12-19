"""IT-82R2S2. Offline provider confirmation, no bank changes or money movement.

Proposed contract: an operator opts in through protected startup configuration
UAD_PAYMENT_PAYOUT_DESTINATION_ID. Store confirmed arrangements as internal
merchant_payout_arrangements documents, separate from actual payout events.
"""
import json
import logging
from datetime import datetime

import httpx
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    MERCHANT_ACCOUNT_ID, TEST_KEY, billing_client, sandbox as configured_sandbox,
)


DESTINATION = "ba_IT82Approved"
ROUTING = "000000019"
FINGERPRINT = "synthetic-private-bank-fingerprint"
HOLDER = "Synthetic Private Bank Holder"


@pytest.fixture
def sandbox(configured_sandbox, monkeypatch, request, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("UAD_PAYMENT_PAYOUT_DESTINATION_ID", DESTINATION)
    calls = []

    def respond(transport, req):
        calls.append((req.method, req.url.host, req.url.path))
        assert req.method == "GET" and req.url.scheme == "https"
        assert req.url.host == "api.stripe.com" and req.url.path == "/v1/account"
        assert req.headers["authorization"] == "Bearer " + TEST_KEY
        bank = dict(object="bank_account", id=request.param, currency="usd",
                    default_for_currency=True, status="verified", last4="4242",
                    routing_number=ROUTING, fingerprint=FINGERPRINT, account_holder_name=HOLDER)
        return httpx.Response(200, json={
            "object": "account", "id": MERCHANT_ACCOUNT_ID, "charges_enabled": True,
            "payouts_enabled": True, "default_currency": "usd",
            "external_accounts": {"object": "list", "data": [bank], "has_more": False},
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    return calls, request.param


@pytest.mark.parametrize("sandbox", [DESTINATION, "ba_IT82Other"], indirect=True,
                         ids=["confirmed", "different-bank"])
def test_record_the_approved_business_payout_arrangement(billing_client, sandbox, caplog):
    calls, reported = sandbox
    with CustomerValidationStore().connection() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        documents = []
        if "merchant_payout_arrangements" in tables:
            documents = [doc for doc, in db.execute("SELECT document FROM merchant_payout_arrangements")]
        for table in ("merchant_payouts", "credit_purchases", "cv_credit_lots", "cv_credit_history"):
            if table in tables:
                assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0

    logged = "\n".join(record.getMessage() + repr(vars(record))
                       for phase in ("setup", "call") for record in caplog.get_records(phase))
    for secret in (TEST_KEY, ROUTING, FINGERPRINT, HOLDER):
        assert secret not in logged and all(secret not in doc for doc in documents)
    assert calls == [("GET", "api.stripe.com", "/v1/account")], (
        "IT-82R2S2: verify the operator-designated destination with the sandbox merchant"
    )
    if reported != DESTINATION:
        assert not documents, "A different bank cannot confirm the designated arrangement"
        return

    assert len(documents) == 1
    arrangement = json.loads(documents[0])
    expected = dict(provider="stripe", merchant_environment="sandbox",
                    merchant_account_id=MERCHANT_ACCOUNT_ID, destination_id=DESTINATION,
                    currency="USD", status="confirmed")
    assert expected.items() <= arrangement.items()
    assert datetime.fromisoformat(arrangement["confirmed_at"]).tzinfo is not None
    assert not {"payout_id", "paid_at", "amount_cents"}.intersection(arrangement)
