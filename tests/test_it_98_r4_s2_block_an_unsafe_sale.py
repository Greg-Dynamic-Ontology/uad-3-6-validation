"""IT-98R4S2. Reject unsafe sales and identify the affected server-side package."""
import json
import socket

import httpx
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.adapters.stripe_checkout import _StripeCheckout
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import _credits
from tests.test_it_98_r4_s1_match_the_live_catalog_to_the_server import (
    ACCOUNT_ID, APPROVED, PRICE_IDS, billing_client, sandbox as catalog,
)

PACKAGE = "uad-credits-500"


@pytest.fixture
def sandbox(catalog, request, monkeypatch):
    problem = request.param
    sessions, prices = catalog
    price = prices[PRICE_IDS[PACKAGE]]
    if problem == "missing-mapping":
        remaining = {k: v for k, v in PRICE_IDS.items() if k != PACKAGE}
        monkeypatch.setenv("UAD_PAYMENT_PRICE_MAP", json.dumps(remaining))
    elif problem == "inactive-product":
        original = _StripeCheckout.transport

        def inactive_product(req):
            response = original.handle_request(req)
            if req.url.path == "/v1/prices/" + price["id"]:
                data = response.json()
                data["product"]["active"] = False
                return httpx.Response(200, json=data)
            return response

        monkeypatch.setattr(_StripeCheckout, "transport", httpx.MockTransport(inactive_product))
    elif problem == "inactive-price":
        price["active"] = False
    elif problem == "sandbox-price":
        price["livemode"] = False
    elif problem == "wrong-amount":
        price["unit_amount"] += 1
    elif problem == "wrong-currency":
        price["currency"] = "eur"
    return problem, sessions


@pytest.mark.parametrize("sandbox", [
    "missing-mapping", "inactive-product", "inactive-price", "sandbox-price",
    "wrong-amount", "wrong-currency", "modified-credit-count",
], indirect=True)
def test_block_an_unsafe_sale(sandbox, billing_client, monkeypatch, caplog):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection during simulated checkout")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    problem, sessions = sandbox
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": PACKAGE})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    assert quote["package_id"] == PACKAGE and quote["quantity"] == APPROVED[PACKAGE][0]
    payload = {**account, "quote_id": quote_id}
    if problem == "modified-credit-count":
        payload["quantity"] = quote["quantity"] + 1

    before = _credits()
    caplog.clear()
    response = billing_client.post("/credit-checkouts", json=payload,
                                   headers={"Idempotency-Key": "it98-unsafe-sale"})
    assert not sessions, "Unsafe request reached Stripe session creation"
    assert response.status_code in (400, 403, 409, 422, 503)
    assert "checkout_url" not in response.json()
    assert _credits() == before
    with CustomerValidationStore().connection() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='credit_purchases'").fetchone():
            for row in db.execute("SELECT document FROM credit_purchases"):
                purchase = json.loads(row[0])
                assert not purchase.get("checkout_id") and purchase["status"] != "paid"

    logged = "\n".join(r.getMessage() + repr(vars(r)) for r in caplog.records)
    public = response.text + repr(response.headers.raw)
    for secret in ("sk_live_dummyIT98Catalog", "whsec_IT98Catalog"):
        assert secret not in public + logged
    assert PACKAGE in response.text or PACKAGE in logged, (
        f"Checkout blocked for {problem}, but no safe diagnostic identified {PACKAGE}"
    )
