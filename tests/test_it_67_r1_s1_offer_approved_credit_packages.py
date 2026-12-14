"""IT-67R1S1: offer approved credit packages before payment.

Proposed HTTP/UI contract: GET /credit-packages?customer_account_id=...
returns server-rendered HTML with a versioned catalog and identifiable packages.
The data-testid hooks below identify displayed fields, not hidden JSON answers.

This is an isolated application acceptance test, not a live WorkOS test.
Only the external verified-identity boundary is substituted. Account membership,
authorization policy, routing, catalog data, and HTML rendering remain real.
No catalog response, prices, payment outcome, or credit balance is mocked.
The only database used is created under pytest's temporary directory.
No running server, existing credits, or payment-provider credentials are needed.
"""

from decimal import Decimal
import re

import pytest
from fastapi.testclient import TestClient
from lxml import html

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


@pytest.fixture
def billing_client(tmp_path, monkeypatch, request):
    """Supply the Given: an active account and authorized billing administrator."""
    # IS-8R1S2: supply isolated sandbox settings before application startup.
    # Explicit environment-selection fixtures own their own mode and merchant.
    if "configured_environment" not in request.fixturenames:
        monkeypatch.setenv("UAD_PAYMENT_ENVIRONMENT", "sandbox")
        monkeypatch.setenv("UAD_PAYMENT_MERCHANT_ACCOUNT_ID",
                           getattr(request.module, "MERCHANT_ACCOUNT_ID", "catalog-only"))
    monkeypatch.setenv("UAD_PAYMENT_PROVIDER_API_KEY", "dummy-provider-key")
    monkeypatch.setenv("UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET", "dummy-signing-secret")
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


def _displayed_text(parent, test_id):
    nodes = parent.xpath('.//*[@data-testid=$value]', value=test_id)
    assert len(nodes) == 1, f"Expected one displayed {test_id} field."
    node = nodes[0]
    assert node.tag not in {"script", "style", "input", "template"}
    assert not node.xpath('ancestor-or-self::*[@hidden or @aria-hidden="true"]')
    text = " ".join(node.text_content().split())
    assert text, f"{test_id} must contain customer-readable text."
    return text


@pytest.mark.parametrize(
    "credits, price_cents",
    [(100, 50000), (500, 210000), (1000, 400000)],
    ids=["100-credits-500-USD", "500-credits-2100-USD", "1000-credits-4000-USD"],
)
def test_it_67_r1_s1_offer_approved_credit_packages(billing_client, credits, price_cents):
    response = billing_client.get(
        "/credit-packages", params={"customer_account_id": ACCOUNT_ID}
    )
    assert response.status_code == 200, (
        "IT-67R1S1: an authorized billing administrator must be able to view "
        f"the credit-package catalog before payment; got HTTP {response.status_code}."
    )
    assert response.headers.get("content-type", "").startswith("text/html")
    document = html.fromstring(response.text)
    catalogs = document.xpath('//*[@data-testid="credit-package-catalog"]')
    assert len(catalogs) == 1, "The page must display one credit-package catalog."
    catalog = catalogs[0]
    version = _displayed_text(catalog, "catalog-version")
    assert version.strip(), "The displayed catalog must identify its version."
    assert _displayed_text(catalog, "catalog-currency") == "USD"

    packages = catalog.xpath('.//*[@data-testid="credit-package"]')
    assert packages, "The catalog must display its available packages."
    ids = [_displayed_text(p, "package-id") for p in packages]
    assert len(set(ids)) == len(ids), "Each offered package needs a distinct identity."
    matches = []
    for package in packages:
        quantity_text = _displayed_text(package, "credit-quantity").replace(",", "")
        assert re.fullmatch(r"[1-9][0-9]*", quantity_text), "Display an integer credit quantity."
        if int(quantity_text) == credits:
            matches.append(package)
    assert len(matches) == 1, f"Offer exactly one package for {credits} credits."
    price_text = _displayed_text(matches[0], "total-price")
    assert re.fullmatch(r"\$?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\.[0-9]{2}", price_text), (
        "Display the total USD price with two decimal places."
    )
    actual_cents = Decimal(price_text.removeprefix("$").replace(",", "")) * 100
    assert actual_cents == price_cents, (
        f"{credits} credits must cost {price_cents} USD cents; got {actual_cents}."
    )
