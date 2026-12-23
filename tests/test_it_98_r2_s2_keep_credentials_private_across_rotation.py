"""IT-98R2S2. Rotate synthetic Stripe credentials across two UAD lifespans."""
import logging
import os
import secrets
import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import PRICE_MAP, standard_price
from app import main
from app.adapters.customer_rdf_store import CustomerRdfStore
from app.adapters.customer_validation_store import CustomerValidationStore
from app.adapters.stripe_checkout import _StripeCheckout
from app.api import customer_validation_entry as entry
from app.core.service_credentials import PAYMENT_KEY, SIGNING_SECRET
from app.services.account_cycle_validation import CycleStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID,
)


def test_keep_credentials_private_across_rotation(tmp_path, monkeypatch, caplog, capsys):
    old, new = [("sk_live_" + secrets.token_hex(16), "whsec_" + secrets.token_hex(16))
                for _ in range(2)]
    path = tmp_path / "rotation.sqlite3"
    merchant = "acct_IT98Rotation"
    for name, value in {
        "UAD_CUSTOMER_STORE": str(path),
        "UAD_DEPLOYMENT_ENVIRONMENT": "test",
        "UAD_PAYMENT_PRICE_MAP": PRICE_MAP,
        "UAD_PAYMENT_PROVIDER": "stripe",
        "UAD_PAYMENT_ENVIRONMENT": "production",
        "UAD_PAYMENT_MERCHANT_ACCOUNT_ID": merchant,
        "UAD_PAYMENT_SUCCESS_URL": "https://uad.example.test/payment/return",
        "UAD_PAYMENT_CANCEL_URL": "https://uad.example.test/payment/cancel",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("UAD_PAYMENT_PAYOUT_DESTINATION_ID", raising=False)
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": IDENTITY_ID})
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    CycleStore().initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (USER_ID, IDENTITY_ID, "Test Billing", "12025550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (ACCOUNT_ID, "Rotation", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value))

    def rotate(pair):
        monkeypatch.setenv(PAYMENT_KEY, pair[0])
        monkeypatch.setenv(SIGNING_SECRET, pair[1])

    calls = []
    outputs = []

    def respond(request):
        assert request.url.host == "api.stripe.com"
        auth = request.headers.get("authorization")
        calls.append((request.method, request.url.path, auth == "Bearer " + new[0]))
        if request.method == "GET" and request.url.path == "/v1/account":
            return httpx.Response(200, json={"object": "account", "id": merchant, "charges_enabled": True})
        if request.method == "GET" and request.url.path == "/v1/prices/price_IT98Standard":
            return standard_price()
        # Never let the provider's untrusted diagnostic escape into UAD output.
        raise RuntimeError(" ".join(old + new))

    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection")

    def capture_rdf(self, dataset, *, actor_id):
        outputs.append(("RDF", dataset.serialize(format="nt").encode()))

    monkeypatch.setattr(CustomerRdfStore, "commit", capture_rdf)
    monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(respond))
    caplog.set_level(logging.INFO)
    account = {"customer_account_id": ACCOUNT_ID}
    rotate(old)
    with TestClient(main.app, follow_redirects=False) as client:
        rotate(new)
        if any(main.app.state._credentials.get(k) != v
               for k, v in zip((PAYMENT_KEY, SIGNING_SECRET), old)):
            pytest.fail("Running server did not retain its original settings")
        selected = client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
        assert selected.status_code == 201
        quote_id = selected.json()["quote_id"]
        accepted = client.post(f"/credit-quotes/{quote_id}/accept", json=account)
        assert accepted.status_code == 200
    assert not calls

    with TestClient(main.app, follow_redirects=False) as client:
        if any(main.app.state._credentials.get(k) != v or k in os.environ
               for k, v in zip((PAYMENT_KEY, SIGNING_SECRET), new)):
            pytest.fail("Restart did not consume both replacement settings")
        with monkeypatch.context() as guard:
            guard.setattr(socket.socket, "connect", offline)
            guard.setattr(socket.socket, "connect_ex", offline)
            failed = client.post("/credit-checkouts", json={**account, "quote_id": quote_id},
                                 headers={"Idempotency-Key": "it98-rotation"})
        assert failed.status_code == 503
        assert failed.json().get("diagnostic_id")
    assert calls == [
        ("GET", "/v1/account", True), ("GET", "/v1/prices/price_IT98Standard", True),
        ("POST", "/v1/checkout/sessions", True),
    ]
    for response in (selected, accepted, failed):
        outputs.append(("browser", response.content + repr(response.headers.raw).encode()))
    captured = capsys.readouterr()
    outputs.append(("diagnostics", (caplog.text + captured.out + captured.err).encode()))
    for record in caplog.records:
        outputs.append(("structured log", repr(vars(record)).encode()))
    with store.connection() as db:
        outputs.append(("SQLite and stored evidence", "\n".join(db.iterdump()).encode()))
    for file in tmp_path.rglob("*"):
        if file.is_file():
            outputs.append(("persisted artifact", file.read_bytes()))
    for channel, content in outputs:
        if any(value.encode() in content for value in old + new):
            pytest.fail(f"Credential exposed in {channel}", pytrace=False)
