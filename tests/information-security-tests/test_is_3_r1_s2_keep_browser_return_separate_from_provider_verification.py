"""IS-3R1S2: browser success parameters are not captured-payment evidence.

Exercise the existing purchase JSON, status HTML and receipt routes with forged
success claims. No provider notification is delivered and no capture is verified.
Explicit reconciliation obtains a trusted pending result after the return.
References IT-67R3S3 and IS-3R1S2; historical files remain unchanged.
TestClient requests represent the returned browser request; Playwright renders
the server response. This is not a live provider redirect/navigation test.
Only external identity/provider boundaries are substituted; data is temporary.
"""
from contextlib import closing
import sqlite3

from playwright.sync_api import expect

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "is3-r1s2-merchant"


class CheckoutOnlyProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID

    def __init__(self):
        self.verification_calls = 0
        self.payment_checks = []
        self.payment = None

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        return {
            "checkout_id": "checkout-r3s3",
            "checkout_url": "https://payments.example.test/checkout/r3s3",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": MERCHANT_ACCOUNT_ID,
        }

    def verify_payment(self, *, checkout_id):
        self.payment_checks.append(checkout_id)
        assert self.payment is not None
        assert checkout_id == self.payment["checkout_id"]
        return dict(self.payment)

    def verify_notification(self, *, raw_body, signature):
        self.verification_calls += 1
        raise ValueError("No authenticated capture exists for this scenario.")


def _financial_snapshot():
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        return {
            table: db.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            for table in ("credit_purchases", "credit_purchase_quotes",
                          "cv_credit_lots", "cv_credit_history")
        }


def test_is_3_r1_s2_keep_browser_return_separate_from_provider_verification(
    billing_client, monkeypatch, page,
):
    from app.api import customer_validation_entry as entry

    provider = CheckoutOnlyProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r3s3", ACCOUNT_ID, "prior-payment", 17))

    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert selected.status_code == 201
    accepted = billing_client.post(
        f"/credit-quotes/{selected.json()['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200
    quote = accepted.json()
    started = billing_client.post("/credit-checkouts", json={
        "customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"],
    })
    assert started.status_code == 201
    checkout = started.json()
    url = f"/credit-purchases/{checkout['purchase_id']}"
    account = {"customer_account_id": ACCOUNT_ID}
    original = billing_client.get(url, params=account)
    assert original.status_code == 200
    assert original.json()["status"] == "pending"
    assert CycleStore().available_credits(ACCOUNT_ID) == 17
    before = _financial_snapshot()
    before_credits = {k: before[k] for k in ("cv_credit_lots", "cv_credit_history")}

    claims = {
        **account,
        "success": "true",
        "status": "paid",
        "payment_status": "paid",
        "redirect_status": "succeeded",
        "captured": "true",
        "payment_id": "browser-forged-payment",
        "session_id": checkout["checkout_id"],
        "checkout_id": checkout["checkout_id"],
        "amount_cents": str(quote["price_cents"]),
        "currency": quote["currency"],
    }
    for _ in range(2):
        # Repeated returns/refreshes must not transform a claim into evidence.
        response = billing_client.get(url + "/status", params=claims)
        assert response.status_code == 200, (
            "IS-3R1S2: show the recorded purchase state after a browser return."
        )
        assert response.headers["content-type"].startswith("text/html")
        page.set_content(response.text)
        for test_id, value in {
            "purchase-status": "Payment pending",
            "purchase-id": checkout["purchase_id"],
            "purchase-account-id": ACCOUNT_ID,
            "available-credit-balance": "17",
            "purchase-credit-message": "No purchased credits have been issued for this purchase.",
        }.items():
            field = page.get_by_test_id(test_id)
            expect(field).to_have_count(1)
            expect(field).to_be_visible()
            expect(field).to_have_text(value)
        claimed_purchase = billing_client.get(url, params=claims)
        assert claimed_purchase.status_code == 200
        assert claimed_purchase.json() == original.json(), (
            "Browser parameters must not confirm or rewrite the recorded purchase."
        )
        receipt = billing_client.get(url + "/receipt", params=claims)
        assert receipt.status_code == 409, (
            "A browser success claim must not produce a confirmed payment receipt."
        )
        assert _financial_snapshot() == before, (
            "Browser success claims must not change purchase, quote, credit lots or ledger."
        )
        assert CycleStore().available_credits(ACCOUNT_ID) == 17

    assert provider.verification_calls == 0
    persisted = billing_client.get(url, params=account)
    assert persisted.status_code == 200
    assert persisted.json() == original.json()
    # Use the existing explicit reconciliation path after the browser return.
    # The provider's independently obtained pending result contradicts the
    # browser's paid/captured claims. No notification is manufactured from them.
    provider.payment = {
        "event_id": "is3-r1-s2-trusted-pending",
        "payment_id": "is3-r1-s2-provider-payment",
        "status": "pending",
        "purchase_id": checkout["purchase_id"],
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
    }
    assert provider.payment_checks == []
    origin = str(billing_client.base_url).rstrip("/")
    verified = billing_client.post(
        url + "/reconcile",
        params={**claims, "checkout_id": "browser-forged-checkout"},
        json={"customer_account_id": ACCOUNT_ID},
        headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"},
    )
    assert verified.status_code == 200, verified.text
    assert provider.payment_checks == [checkout["checkout_id"]], (
        "Obtain trusted evidence for the stored checkout, never the browser's claimed identity."
    )
    assert provider.verification_calls == 0
    recorded = billing_client.get(url, params=account)
    assert recorded.status_code == 200
    assert recorded.json()["status"] == "pending"
    assert recorded.json()["accepted_quote"] == quote
    assert recorded.json()["checkout_id"] == checkout["checkout_id"]
    assert recorded.json()["customer_account_id"] == ACCOUNT_ID
    after = _financial_snapshot()
    assert {k: after[k] for k in before_credits} == before_credits
    assert CycleStore().available_credits(ACCOUNT_ID) == 17
    receipt = billing_client.get(url + "/receipt", params=claims)
    assert receipt.status_code == 409
    status = billing_client.get(url + "/status", params=claims)
    assert status.status_code == 200
    page.set_content(status.text)
    expect(page.get_by_test_id("purchase-status")).to_have_text("Payment pending")
    expect(page.get_by_test_id("available-credit-balance")).to_have_text("17")
    expect(page.get_by_test_id("purchase-credit-message")).to_have_text(
        "No purchased credits have been issued for this purchase."
    )