"""IT-81R2S1. Continue from a pending submission to a purchase.

Proposed response field: purchase_url is a relative link to the authorized
account catalog. The pending identity stays inside UAD. Exercise IT-78 through
the real quote, acceptance and checkout routes with IT-67's sandbox provider.
"""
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


def test_it_81_r2_s1_continue_from_pending_submission_to_purchase(
    billing_client, tmp_path, monkeypatch,
):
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
    provider = RecordingHostedProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    xml = report.read_bytes().decode("utf-8-sig")
    digest = sha256(xml.encode("utf-8")).hexdigest()
    account = {"customer_account_id": ACCOUNT_ID}
    response = billing_client.post(
        "/validation-cycles", params=account,
        headers={"Idempotency-Key": "it81-r2-s1-submit"},
        json={**account, "package_name": report.name, "xml_text": xml},
    )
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
        "IT-81R2S1: an authorized billing user must be able to continue from "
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

    selected = billing_client.post("/credit-quotes", json={**account, "package_id": package})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    quote = accepted.json()
    assert quote["status"] == "accepted"
    assert (quote["quantity"], quote["price_cents"], quote["currency"]) == (100, 50000, "USD")
    assert not provider.calls
    assert retained() == original

    started = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id})
    assert started.status_code == 201
    checkout = started.json()
    purchase_id = checkout["purchase_id"]
    assert purchase_id and purchase_id not in (pending_id, quote_id)
    assert checkout["checkout_url"] == provider.result["checkout_url"]
    assert checkout["checkout_id"] == provider.result["checkout_id"]
    assert provider.calls == [{
        **account, "purchase_id": purchase_id, "quote_id": quote_id, "package_id": package,
        "quantity": 100, "price_cents": 50000, "currency": "USD",
        "catalog_version": quote["catalog_version"],
    }]
    sent = json.dumps(provider.calls)
    for private in (pending_id, digest, report.name, xml[:60], "xml_text", "ciphertext"):
        assert private not in sent, "Report information reached checkout"
    purchase = provider.purchase_at_call
    assert purchase["purchase_id"] == purchase_id
    assert purchase["customer_account_id"] == ACCOUNT_ID
    assert purchase["actor_id"] == USER_ID
    assert purchase["accepted_quote"] == quote
    assert purchase["status"] == "pending"
    assert retained() == original
    assert ledger.available_credits(ACCOUNT_ID) == 0
    validate.assert_not_called()
