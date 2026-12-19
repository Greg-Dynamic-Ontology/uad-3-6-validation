"""IT-82R1S1. Offline Stripe sandbox contract proposal, no live payment.

Exercise startup selection and the real UAD adapter. Substitute only identity
and the external HTTP transport. No checkout provider is injected.
"""

import socket
from urllib.parse import parse_qs, urlsplit

import httpx
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from app.services.account_cycle_validation import CycleStore
import pytest
from fastapi.testclient import TestClient


from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_authorization import (
    AuthorizationResult,
    CustomerAccountActivity,
    authorize_customer_activity,
)
from app.services.customer_accounts import CustomerAccountMembership, CustomerAccountRole


ACCOUNT_ID = "it67-r1-s1-customer"
USER_ID = "it67-r1-s1-billing-admin"
IDENTITY_ID = "it67-r1-s1-external-identity"


MERCHANT_ACCOUNT_ID = "acct_IT82Synthetic"
TEST_KEY = "sk_test_IT82SyntheticOnly"
SESSION = "cs_test_IT82Synthetic"
DESTINATION = "https://checkout.stripe.com/c/pay/" + SESSION


@pytest.fixture
def sandbox(monkeypatch):
    monkeypatch.setenv("UAD_PAYMENT_PROVIDER", "stripe")
    monkeypatch.setenv("UAD_PAYMENT_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("UAD_PAYMENT_MERCHANT_ACCOUNT_ID", MERCHANT_ACCOUNT_ID)
    monkeypatch.setenv("UAD_PAYMENT_PROVIDER_API_KEY", TEST_KEY)
    monkeypatch.setenv("UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET", "whsec_IT82Synthetic")
    monkeypatch.setenv("UAD_PAYMENT_SUCCESS_URL", "https://uad.example.test/payment/return")
    monkeypatch.setenv("UAD_PAYMENT_CANCEL_URL", "https://uad.example.test/payment/cancel")
    calls = []

    def respond(transport, request):
        if request.url.host != "api.stripe.com":
            raise AssertionError("Unexpected outbound HTTP request")
        assert request.url.scheme == "https" and request.url.port in (None, 443)
        assert request.headers.get("authorization") == "Bearer " + TEST_KEY
        if request.method == "GET" and request.url.path == "/v1/account":
            calls.append(("account", None, None))
            return httpx.Response(200, json={
                "object": "account", "id": MERCHANT_ACCOUNT_ID, "charges_enabled": True,
            })
        assert request.method == "POST" and request.url.path == "/v1/checkout/sessions"
        assert request.headers["content-type"].startswith("application/x-www-form-urlencoded")
        form = parse_qs(request.read().decode(), keep_blank_values=True, strict_parsing=True)
        purchase_id, = form["client_reference_id"]
        calls.append(("checkout", form, _read_purchase(purchase_id)))
        return httpx.Response(200, json={
            "object": "checkout.session", "id": SESSION, "livemode": False,
            "client_reference_id": purchase_id, "url": DESTINATION, "status": "open",
            "mode": "payment", "payment_status": "unpaid", "amount_total": 210000,
            "currency": "usd",
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    return calls


@pytest.fixture
def billing_client(sandbox, tmp_path, monkeypatch):
    store_path = tmp_path / "customer-validation.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(store_path))
    store = CustomerValidationStore()
    assert store.path == store_path.resolve()
    with store.connection() as db:
        db.execute(
            "INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
            (USER_ID, IDENTITY_ID, "IT-67 Billing Administrator", "12025550123", 1),
        )
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                   (ACCOUNT_ID, "IT-67 Test Account", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value, 1))

    membership = CustomerAccountMembership(
        human_user_id=USER_ID,
        customer_account_id=ACCOUNT_ID,
        role=CustomerAccountRole.BILLING_ADMINISTRATOR,
        active=True,
    )
    assert authorize_customer_activity(
        membership, ACCOUNT_ID, CustomerAccountActivity.PURCHASE_VALIDATION_CREDITS
    ).result is AuthorizationResult.ALLOWED

    from app import main
    from app.api import customer_validation_entry

    monkeypatch.setattr(
        customer_validation_entry,
        "_verified_identity",
        lambda request: {"id": IDENTITY_ID},
    )
    with TestClient(main.app, follow_redirects=False) as client:
        context = client.get("/account/context")
        assert context.status_code == 200, "SETUP: prepared identity must resolve."
        identity = context.json()
        assert identity["user_account_id"] == USER_ID
        assert identity["operating_mode"] == "standard"
        account = next(a for a in identity["accounts"] if a["customer_account_id"] == ACCOUNT_ID)
        assert CustomerAccountRole.BILLING_ADMINISTRATOR.value in account["roles"]
        yield client


def test_it_82_r1_s1_create_hosted_checkout_through_configured_integration(
    sandbox, billing_client, monkeypatch,
):
    def offline(*args, **kwargs):
        raise AssertionError("Network access is prohibited during checkout")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    CycleStore().initialize()
    before = _credits()
    assert before == ([], [])
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={
        **account, "package_id": "uad-credits-500",
    })
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    assert quote["status"] == "accepted"
    assert (quote["quantity"], quote["price_cents"], quote["currency"]) == (500, 210000, "USD")
    assert not any(kind == "checkout" for kind, _, _ in sandbox)

    response = billing_client.post(
        "/credit-checkouts", json={**account, "quote_id": quote_id},
        headers={"Idempotency-Key": "it82-r1-s1-order"},
    )
    assert response.status_code == 201, (
        "IT-82R1S1: the configured Stripe sandbox integration must start hosted "
        f"checkout for the accepted quote. Received HTTP {response.status_code}."
    )
    checkout = response.json()
    purchase_id = checkout["purchase_id"]
    assert purchase_id and checkout["quote_id"] == quote_id
    assert checkout["customer_account_id"] == ACCOUNT_ID
    assert checkout["checkout_id"] == SESSION
    assert checkout["checkout_url"] == DESTINATION
    destination = urlsplit(checkout["checkout_url"])
    assert (destination.scheme, destination.netloc) == ("https", "checkout.stripe.com")

    assert [kind for kind, _, _ in sandbox].count("checkout") == 1
    assert sandbox[0][0] == "account", "Verify the sandbox merchant before creating checkout"
    _, form, pending = next(call for call in sandbox if call[0] == "checkout")
    assert pending and pending["purchase_id"] == purchase_id
    assert pending["status"] == "pending" and pending["checkout_id"] is None
    assert pending["actor_id"] == USER_ID and pending["customer_account_id"] == ACCOUNT_ID
    assert pending["accepted_quote"] == quote
    assert pending["merchant_environment"] == "sandbox"
    assert pending["merchant_account_id"] == MERCHANT_ACCOUNT_ID
    assert form["mode"] == ["payment"]
    assert form["client_reference_id"] == [purchase_id]
    assert form["line_items[0][quantity]"] == ["1"]
    assert form["line_items[0][price_data][unit_amount]"] == [str(quote["price_cents"])]
    assert form["line_items[0][price_data][currency]"] == [quote["currency"].lower()]
    assert not any(k.startswith("line_items[") and not k.startswith("line_items[0]") for k in form)
    for field in ("quote_id", "package_id", "quantity", "catalog_version"):
        assert form[f"metadata[{field}]"] == [str(quote[field])]
    stored = _read_purchase(purchase_id)
    assert stored == {**pending, "checkout_id": SESSION, "checkout_url": DESTINATION}
    assert _credits() == before, "Hosted checkout alone cannot issue credits"
    assert TEST_KEY not in response.text and TEST_KEY not in str(stored)
