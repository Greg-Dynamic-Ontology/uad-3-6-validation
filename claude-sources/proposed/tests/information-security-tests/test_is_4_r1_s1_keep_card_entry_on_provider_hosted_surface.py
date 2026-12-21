"""IS-4R1S1: card entry stays on the provider-hosted surface.

Scenario (features/information-security/IS-4-...feature, @IS-4R1S1):
  When a customer purchases validation credits
  Then UAD directs card entry to the approved provider-hosted surface
  And UAD does not provide its own card-number or card-security-code fields
  And UAD retains provider references rather than raw card credentials

References IT-67R2S1 (hosted checkout), IS-2R3S1 (approved checkout
destination), IS-3R2S1 (explicit merchant identity), IT-78 and ADR-0023.
This test does not claim that provider-hosted checkout alone establishes
compliance with every payment-security obligation (IS-4 feature comment).

The test provider deliberately over-shares: its checkout result and its
verified capture event both carry raw card data, so the test can observe
whether UAD keeps only provider references. The card number is a payment
provider's published test card number and the security code is a synthetic
value; neither is a real credential.

Expected results (stated here, not taken from the code's output):
  * Purchase path: GET /credit-packages, POST /credit-quotes, accept, POST
    /credit-checkouts, verified capture, GET purchase status page, GET
    receipt page. Every step succeeds for the authorized billing user.
  * The checkout response's checkout_url is on the approved provider origin
    https://payments.example.test, and the response has no card fields.
  * No HTML page in the purchase path contains an input, select or textarea
    whose name, id, autocomplete, placeholder, aria-label or label text
    identifies a card number or card security code (cc-number, cc-csc, card,
    cvc, cvv, csc, security code, PAN). The JavaScript served under
    /assets/js/ contains no card-entry field either.
  * After capture, the purchase record keeps provider references:
    checkout_id, checkout_url and payment_id.
  * The raw card number and security code appear nowhere: not in any API
    response or page in the path, and not anywhere in the customer store
    (full SQL dump), including under key names such as card_number or cvc.

Decisions deliberately left open: which provider is selected; card data
arriving at other endpoints (IS-4R1S2); logs (IS-4R1S2, IS-4R3S1).

All data is temporary. Only external identity and the provider are
substituted.
"""

from html.parser import HTMLParser
import json
import re
import sqlite3

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


MERCHANT_ACCOUNT_ID = "is4-r1s1-provider-merchant"
MERCHANT_ENVIRONMENT = "sandbox"
SIGNATURE = "synthetic-verified-is4-r1s1"
PROVIDER_ORIGIN = "https://payments.example.test"
# A payment provider's published test card number and a synthetic code.
RAW_CARD_NUMBER = "4242424242424242"
RAW_SECURITY_CODE = "7319"
RAW_CARD = {
    "card_number": RAW_CARD_NUMBER,
    "cvc": RAW_SECURITY_CODE,
    "exp_month": 12,
    "exp_year": 2034,
}
CARD_FIELD = re.compile(
    r"cc-number|cc-csc|cc-exp|card|cvc|cvv|csc|security[\s_-]*code|\bpan\b",
    re.IGNORECASE,
)


class OverSharingProvider:
    merchant_environment = MERCHANT_ENVIRONMENT
    merchant_account_id = MERCHANT_ACCOUNT_ID
    allowed_checkout_origins = (PROVIDER_ORIGIN,)

    def __init__(self):
        self.checkouts = []

    def create_checkout(self, **terms):
        self.checkouts.append(terms)
        return {
            "checkout_id": "checkout-is4-r1s1",
            "checkout_url": f"{PROVIDER_ORIGIN}/checkout/is4-r1s1",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": self.merchant_account_id,
            "payment_method": dict(RAW_CARD),
        }

    def verify_notification(self, *, raw_body, signature):
        assert signature == SIGNATURE
        return json.loads(raw_body)


class FormFieldCollector(HTMLParser):
    """Collect form controls and label text from one HTML document."""

    def __init__(self):
        super().__init__()
        self.controls = []
        self.labels = []
        self._in_label = False

    def handle_starttag(self, tag, attrs):
        if tag in {"input", "select", "textarea"}:
            self.controls.append((tag, dict(attrs)))
        elif tag == "label":
            self._in_label = True

    def handle_endtag(self, tag):
        if tag == "label":
            self._in_label = False

    def handle_data(self, data):
        if self._in_label and data.strip():
            self.labels.append(data.strip())


def _card_entry_fields(html):
    collector = FormFieldCollector()
    collector.feed(html)
    found = []
    for tag, attrs in collector.controls:
        described = " ".join(str(attrs.get(name) or "") for name in (
            "name", "id", "autocomplete", "placeholder", "aria-label", "inputmode",
        ))
        if CARD_FIELD.search(described):
            found.append((tag, attrs))
    found.extend(("label", text) for text in collector.labels if CARD_FIELD.search(text))
    return found


def _store_dump():
    path = CustomerValidationStore().path.resolve()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        return "\n".join(db.iterdump())


def _assert_no_raw_card(text, where):
    assert RAW_CARD_NUMBER not in text, f"{where} must not contain the raw card number."
    assert not re.search(r'"(card_number|cvc|cvv|security_code)"', text), (
        f"{where} must not carry raw card credential fields."
    )


def test_is_4_r1_s1_keep_card_entry_on_provider_hosted_surface(billing_client, monkeypatch):
    from app.api import customer_validation_entry as entry

    provider = OverSharingProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    pages = {}

    # When a customer purchases validation credits.
    catalog = billing_client.get("/credit-packages", params=account)
    assert catalog.status_code == 200
    pages["credit packages page"] = catalog.text
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert selected.status_code == 201
    accepted = billing_client.post(
        f"/credit-quotes/{selected.json()['quote_id']}/accept", json=account,
    )
    assert accepted.status_code == 200
    quote = accepted.json()
    started = billing_client.post("/credit-checkouts",
        headers={"Idempotency-Key": "is4-r1s1-purchase"},
        json={"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]})
    assert started.status_code == 201
    checkout = started.json()
    purchase_id = checkout["purchase_id"]

    # Then UAD directs card entry to the approved provider-hosted surface.
    assert checkout["checkout_url"] == f"{PROVIDER_ORIGIN}/checkout/is4-r1s1", (
        "Card entry must be directed to the approved provider-hosted checkout."
    )
    assert len(provider.checkouts) == 1
    assert not any(CARD_FIELD.search(key) for key in provider.checkouts[0]), (
        "UAD must not send card fields to the provider; the provider collects them."
    )
    _assert_no_raw_card(started.text, "The checkout response")

    capture = {
        "event_id": "capture-is4-r1s1",
        "payment_id": "captured-payment-is4-r1s1",
        "status": "captured",
        "purchase_id": purchase_id,
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": MERCHANT_ENVIRONMENT,
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
        "payment_method": dict(RAW_CARD),
    }
    captured = billing_client.post("/payment-notifications", content=json.dumps(capture),
        headers={"Content-Type": "application/json", "Payment-Signature": SIGNATURE})
    assert captured.status_code == 200, "SETUP: the verified capture must succeed."
    _assert_no_raw_card(captured.text, "The notification acknowledgement")

    url = f"/credit-purchases/{purchase_id}"
    status_page = billing_client.get(url + "/status", params=account)
    assert status_page.status_code == 200
    pages["purchase status page"] = status_page.text
    receipt = billing_client.get(url + "/receipt", params=account)
    assert receipt.status_code == 200
    pages["receipt page"] = receipt.text

    # And UAD does not provide its own card-number or card-security-code fields.
    for name, html in pages.items():
        assert _card_entry_fields(html) == [], f"The {name} must not offer card entry."
        _assert_no_raw_card(html, f"The {name}")
    from app import main

    scripts = sorted((main.SITE_DIRECTORY / "assets" / "js").glob("*.js"))
    assert scripts, "SETUP: the served client scripts must be found."
    for script in scripts:
        served = billing_client.get(f"/assets/js/{script.name}")
        assert served.status_code == 200, f"SETUP: /assets/js/{script.name} must be served."
        assert not re.search(r"cc-number|cc-csc|cardnumber|card[_-]?number|\bcvc\b|\bcvv\b",
                             served.text, re.IGNORECASE), (
            f"/assets/js/{script.name} must not build card-entry fields."
        )

    # And UAD retains provider references rather than raw card credentials.
    purchase = billing_client.get(url, params=account)
    assert purchase.status_code == 200
    record = purchase.json()
    assert record["status"] == "paid"
    assert record["checkout_id"] == checkout["checkout_id"]
    assert record["checkout_url"] == checkout["checkout_url"]
    assert record["payment_id"] == capture["payment_id"]
    _assert_no_raw_card(purchase.text, "The purchase record")
    _assert_no_raw_card(_store_dump(), "The customer store")
