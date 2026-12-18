"""IT-81R2S3. Preserve a retained submission after unsuccessful sandbox payment.
Uses IT-81R1S3 recovery and IT-67 checkout, notification and retry behavior.
"""
from datetime import datetime, timedelta, timezone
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


@pytest.mark.parametrize("outcome", ["canceled", "declined", "unverified"])
def test_it_81_r2_s3_preserve_pending_state_after_unsuccessful_payment(
    billing_client, tmp_path, monkeypatch, outcome,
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
            headers={"Idempotency-Key": "it81-r2-s3-submit"},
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
        "IT-81R2S3: an authorized billing user must be able to continue from "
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

    def status(purchase):
        path = f"/credit-purchases/{purchase['purchase_id']}"
        response = billing_client.get(path, params=account)
        assert response.status_code == 200
        assert response.json()["customer_account_id"] == ACCOUNT_ID
        assert billing_client.get(path + "/receipt", params=account).status_code == 409
        return response.json()["status"]

    def unchanged():
        validate.assert_not_called()
        assert retained() == original, "Payment handling changed or duplicated the pending report"
        assert ledger.available_credits(ACCOUNT_ID) == 0
        sent = json.dumps(provider.calls)
        for private in (pending_id, digest, report.name, "xml_text", "ciphertext"):
            assert private not in sent

    quote, first = new_purchase("it81-first-checkout")
    assert status(first) == "pending"
    assert len(provider.calls) == 1
    unchanged()
    event = {
        **account, "event_id": f"event-{outcome}", "payment_id": "payment-it81",
        "status": "captured" if outcome == "unverified" else outcome,
        "purchase_id": first["purchase_id"], "checkout_id": first["checkout_id"],
        "amount_cents": quote["price_cents"], "currency": quote["currency"],
        "merchant_environment": provider.merchant_environment,
        "merchant_account_id": provider.merchant_account_id,
    }
    signature = "invalid" if outcome == "unverified" else "test-verified"
    notification = billing_client.post(
        "/payment-notifications", content=json.dumps(event),
        headers={"Content-Type": "application/json", "Payment-Signature": signature},
    )
    assert provider.signatures == [signature]
    if outcome == "unverified":
        assert notification.status_code in (400, 401, 403)
        assert status(first) == "pending"
    else:
        assert notification.status_code == 200
        assert status(first) == outcome
    unchanged()

    clock += timedelta(minutes=1)
    recovery = submit()
    assert recovery.status_code == 402
    assert recovery.json()["pending_submission_id"] == pending_id
    assert recovery.json()["purchase_url"] == link
    assert recovery.json()["retention_deadline"] == original["retention_deadline"]
    unchanged()

    if outcome == "unverified":
        # An unresolved checkout may still settle. Reuse its payment identity.
        retry = checkout(quote, "it81-first-checkout")
        assert retry.status_code in (200, 201)
        assert retry.json() == first
        assert len(provider.calls) == 1
    else:
        # A terminal outcome allows a new customer-initiated attempt.
        _, second = new_purchase("it81-second-checkout")
        assert second["purchase_id"] != first["purchase_id"]
        assert second["checkout_id"] != first["checkout_id"]
        assert status(second) == "pending"
        assert status(first) == outcome
        assert len(provider.calls) == 2
    unchanged()

    deadline = datetime.fromisoformat(original["retention_deadline"])
    clock = deadline - timedelta(microseconds=1)
    final_retry = submit()
    assert final_retry.status_code == 402
    assert final_retry.json()["pending_submission_id"] == pending_id
    unchanged()
    clock = deadline
    expired = submit()
    assert expired.status_code == 409
    assert "purchase_url" not in expired.json()
    assert "pending_submission_id" not in expired.json()
    validate.assert_not_called()
    assert ledger.available_credits(ACCOUNT_ID) == 0
