"""IT-81R3S1. Offer resumption after credits become available.

Proposed UI contract on /validation/: an enabled resume-pending-submission
control with data-pending-submission-id. No explicit resume is requested here.
"""
import re
from playwright.sync_api import expect
from datetime import datetime, timezone
import pytest
from hashlib import sha256
import json
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    RecordingHostedProvider,
)

MERCHANT_ACCOUNT_ID = RecordingHostedProvider.merchant_account_id


class OutcomeProvider(RecordingHostedProvider):
    def __init__(self):
        super().__init__()
        self.signatures = []

    def create_checkout(self, **terms):
        result = super().create_checkout(**terms)
        reference = f"it81-checkout-{len(self.calls)}"
        result["checkout_id"] = reference
        result["checkout_url"] = f"https://payments.example.test/hosted/{reference}"
        return result

    def verify_notification(self, *, raw_body, signature):
        self.signatures.append(signature)
        if signature != "test-verified":
            raise ValueError("Unverified synthetic event")
        return json.loads(raw_body)


@pytest.mark.parametrize("source", ["purchase", "grant"])
def test_it_81_r3_s1_offer_resumption_after_credits_become_available(
    billing_client, tmp_path, monkeypatch, page, source,
):
    clock = datetime.now(timezone.utc)
    monkeypatch.setattr(cycles, "now", lambda: clock)
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.VALIDATOR.value))
    assert ledger.available_credits(ACCOUNT_ID) == 0
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    monkeypatch.setattr(main.app.state, "pending_submission_policy", {
        "enabled": True, "version": "it81-synthetic-v1", "retention_seconds": 3600,
        "max_report_bytes": 1024 * 1024, "max_account_bytes": 2 * 1024 * 1024,
    }, raising=False)
    key = AESGCM.generate_key(bit_length=256)
    monkeypatch.setattr(main.app.state, "pending_submission_key", key, raising=False)
    validate = Mock(side_effect=AssertionError("Checkout must not start validation"))
    monkeypatch.setattr(cycles.validation_service, "validate", validate)
    provider = OutcomeProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    xml = report.read_bytes().decode("utf-8-sig")
    digest = sha256(xml.encode("utf-8")).hexdigest()
    account = {"customer_account_id": ACCOUNT_ID}
    def submit():
        return billing_client.post(
            "/validation-cycles", params=account,
            headers={"Idempotency-Key": "it81-r3-s1-submit"},
            json={**account, "package_name": report.name, "xml_text": xml},
        )

    response = submit()
    assert response.status_code == 402
    pending = response.json()
    assert pending["status"] == "pending"
    pending_id = pending["pending_submission_id"]
    assert pending_id and not provider.calls

    def retained():
        with CustomerValidationStore().connection() as db:
            rows = db.execute("SELECT * FROM cv_pending_submissions").fetchall()
            assert len(rows) == 1
            for table in ("cv_credit_history", "cv_credit_lots", "cv_cycles",
                          "cv_validation_entitlements"):
                assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), table
            return dict(rows[0])

    original = retained()
    assert original["customer_account_id"] == ACCOUNT_ID
    assert original["pending_submission_id"] == pending_id
    assert original["content_sha256"] == digest
    assert original["retention_deadline"] == pending["retention_deadline"]
    assert original["status"] == "pending"

    link = pending.get("purchase_url")
    assert isinstance(link, str) and link, (
        "IT-81R3S1: an authorized billing user must be able to continue from "
        "the retained submission to the account credit catalog via purchase_url"
    )
    target = urlsplit(link)
    assert not target.scheme and not target.netloc and not target.fragment
    assert link.startswith("/credit-packages?") and target.path == "/credit-packages"
    assert parse_qs(target.query, keep_blank_values=True) == {"customer_account_id": [ACCOUNT_ID]}
    catalog = billing_client.get(link)
    assert catalog.status_code == 200
    assert 'data-testid="credit-package-catalog"' in catalog.text
    package = "uad-credits-100"
    assert package in catalog.text
    assert retained() == original

    def checkout(quote, request_key):
        return billing_client.post(
            "/credit-checkouts", headers={"Idempotency-Key": request_key},
            json={**account, "quote_id": quote["quote_id"]},
        )

    def new_purchase(request_key):
        assert billing_client.get(link).status_code == 200
        selected = billing_client.post("/credit-quotes", json={**account, "package_id": package})
        assert selected.status_code == 201
        accepted = billing_client.post(
            f"/credit-quotes/{selected.json()['quote_id']}/accept", json=account,
        )
        assert accepted.status_code == 200
        quote = accepted.json()
        assert quote["status"] == "accepted"
        assert (quote["quantity"], quote["price_cents"], quote["currency"]) == (100, 50000, "USD")
        response = checkout(quote, request_key)
        assert response.status_code == 201
        return quote, response.json()

    def snapshot():
        with store.connection() as db:
            return {
                table: [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("cv_credit_history", "cv_credit_lots", "cv_cycles",
                              "cv_validation_entitlements", "cv_pending_submissions")
            }

    page.route("**/*", lambda route: route.abort())

    def open_account():
        view = billing_client.get("/validation/", params=account)
        assert view.status_code == 200
        assert "text/html" in view.headers["content-type"]
        assert xml[:80] not in view.text
        page.set_content(view.text)
        return page.get_by_test_id("resume-pending-submission")

    initial = snapshot()
    expect(open_account()).to_have_count(0)
    assert snapshot() == initial
    if source == "purchase":
        quote, purchase = new_purchase("it81-r3-s1-checkout")
        assert ledger.available_credits(ACCOUNT_ID) == 0
        assert snapshot() == initial
        expect(open_account()).to_have_count(0)
        event = {
            **account, "event_id": "it81-r3-s1-event", "payment_id": "it81-r3-s1-payment",
            "status": "captured", "purchase_id": purchase["purchase_id"],
            "checkout_id": purchase["checkout_id"], "amount_cents": quote["price_cents"],
            "currency": quote["currency"], "merchant_environment": provider.merchant_environment,
            "merchant_account_id": MERCHANT_ACCOUNT_ID,
        }
        response = billing_client.post(
            "/payment-notifications", content=json.dumps(event),
            headers={"Content-Type": "application/json", "Payment-Signature": "test-verified"},
        )
        assert response.status_code == 200
        assert provider.signatures == ["test-verified"]
        assert len(provider.calls) == 1
        paid = billing_client.get(f"/credit-purchases/{purchase['purchase_id']}", params=account)
        assert paid.status_code == 200 and paid.json()["status"] == "paid"
        quantity = quote["quantity"]
        kind = "purchased_credits_issued"
    else:
        # Synthetic committed IT-80 grant. Eligibility is covered by IT-80R1/R2.
        quantity = 7
        kind = "introductory_credits_granted"
        with store.connection() as db:
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                       ("grant-81", ACCOUNT_ID, f"signup:{USER_ID}", quantity))
            cycles.CreditRepository(db).record(
                kind=kind, customer_account_id=ACCOUNT_ID, quantity=quantity,
                lot_id="grant-81", source="signup", invitation_id=None,
                onboarding_event=f"signup:{USER_ID}", offer_version="synthetic-grant-v1",
            )
        assert not provider.calls and not provider.signatures

    funded = snapshot()
    validate.assert_not_called()
    assert ledger.available_credits(ACCOUNT_ID) == quantity
    assert funded["cv_pending_submissions"] == initial["cv_pending_submissions"]
    assert not funded["cv_cycles"] and not funded["cv_validation_entitlements"]
    assert len(funded["cv_credit_lots"]) == 1
    issuance, = funded["cv_credit_history"]
    recorded = json.loads(issuance[1])
    assert recorded["kind"] == kind and recorded["quantity"] == quantity
    assert recorded["customer_account_id"] == ACCOUNT_ID
    for _ in range(2):
        action = open_account()
        assert action.count() == 1, (
            f"IT-81R3S1: after {source}, offer explicit resumption of the retained "
            "submission on the authorized account validation page"
        )
        expect(action).to_be_visible()
        expect(action).to_be_enabled()
        expect(action).to_have_attribute("data-pending-submission-id", pending_id)
        expect(action).to_have_accessible_name(re.compile(r"resume", re.I))
        validate.assert_not_called()
        assert snapshot() == funded, "Viewing the offer must not start work or change the ledger"
        assert ledger.available_credits(ACCOUNT_ID) == quantity
