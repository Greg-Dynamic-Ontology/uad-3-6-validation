"""IT-81R1S3. Retry the same pending submission without resuming paid work."""
import pytest
from hashlib import sha256
from unittest.mock import Mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles


@pytest.mark.parametrize("funded", [False, True], ids=["still-unfunded", "credits-added"])
def test_it_81_r1_s3_retry_the_same_pending_submission(tmp_path, monkeypatch, funded):
    path = tmp_path / "pending.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account, actor = "it81-account", "it81-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it81-identity", "IT81 Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT81", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it81-identity"})
    report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    xml = report.read_bytes().decode("utf-8-sig")
    content = xml.encode("utf-8")
    digest = sha256(content).hexdigest()
    policy = {
        "enabled": True, "version": "it81-synthetic-v1", "retention_seconds": 3600,
        "max_report_bytes": 1024 * 1024, "max_account_bytes": 2 * 1024 * 1024,
    }
    assert 0 < len(content) <= policy["max_report_bytes"]
    monkeypatch.setattr(main.app.state, "pending_submission_policy", policy.copy(), raising=False)
    key = AESGCM.generate_key(bit_length=256)
    monkeypatch.setattr(main.app.state, "pending_submission_key", key, raising=False)
    validate = Mock(side_effect=AssertionError("A retry must not start paid validation"))
    monkeypatch.setattr(cycles.validation_service, "validate", validate)

    def financial_state():
        with CustomerValidationStore().connection() as db:
            return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
                    for table in ("cv_credit_lots", "cv_credit_history",
                                  "cv_validation_entitlements", "cv_cycles", "cv_requests")}

    request_key = "it81-retry-original"
    provider = Mock()
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    def submit(text):
        # Reopen the HTTP client each time to exercise durable retry resolution.
        client = TestClient(main.app, base_url="https://testserver", follow_redirects=False)
        try:
            return client.post(
                "/validation-cycles", params={"customer_account_id": account},
                headers={"Origin": "https://testserver", "Sec-Fetch-Site": "same-origin",
                         "Idempotency-Key": request_key},
                json={"customer_account_id": account, "package_name": report.name,
                      "xml_text": text},
            )
        finally:
            client.close()

    def pending():
        with CustomerValidationStore().connection() as db:
            rows = db.execute("SELECT * FROM cv_pending_submissions").fetchall()
            assert len(rows) == 1, "Expected exactly one durable pending report"
            return dict(rows[0])

    before = financial_state()
    assert not any(before.values())
    assert ledger.available_credits(account) == 0
    first = submit(xml)
    assert first.status_code == 402
    original = first.json()
    assert original["status"] == "pending"
    pending_id = original["pending_submission_id"]
    assert isinstance(pending_id, str) and pending_id.strip()
    saved = pending()
    assert saved["pending_submission_id"] == pending_id
    assert saved["customer_account_id"] == account
    assert saved["status"] == "pending"
    assert saved["content_sha256"] == digest
    assert saved["retention_deadline"] == original["retention_deadline"]
    assert financial_state() == before
    validate.assert_not_called()

    if funded:
        # A positive balance makes an unintended debit observable. No live purchase.
        with store.connection() as db:
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                       ("retry-lot", account, "payment-retry", 100))
            cycles.CreditRepository(db).record(
                kind="purchased_credits_issued", customer_account_id=account,
                lot_id="retry-lot", payment_id="payment-retry", quantity=100,
                purchase_id="purchase-retry", merchant_environment="sandbox",
                catalog_version="synthetic-v1",
            )
    expected = financial_state()
    balance = 100 if funded else 0
    assert ledger.available_credits(account) == balance

    def unchanged():
        validate.assert_not_called()
        assert not provider.mock_calls
        assert financial_state() == expected, "Retry changed credits, requests or validation state"
        assert ledger.available_credits(account) == balance
        assert pending() == saved, "Retry replaced or modified the retained report"

    def replay():
        response = submit(xml)
        assert response.status_code == 402
        body = response.json()
        assert body["status"] == "pending"
        assert body["pending_submission_id"] == pending_id
        assert body["retention_deadline"] == saved["retention_deadline"]
        unchanged()

    replay()
    # A legal XML comment changes the submitted bytes without changing the report name.
    changed = xml + "\n<!-- IT81 changed submission -->\n"
    assert sha256(changed.encode("utf-8")).hexdigest() != digest
    conflict = submit(changed)
    assert conflict.status_code == 409, "The same key cannot identify different report content"
    assert pending_id not in conflict.text
    assert "IT81 changed submission" not in conflict.text
    unchanged()
    # A rejected substitution must not invalidate the original request.
    replay()
