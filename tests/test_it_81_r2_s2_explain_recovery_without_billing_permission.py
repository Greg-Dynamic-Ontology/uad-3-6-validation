"""IT-81R2S2. Explain recovery when the submitter cannot purchase credits.

Request recovery by replaying the original pending request (IT-81R1S3).
Exercise current account authorization, including loss of billing access.
"""
from datetime import datetime, timedelta, timezone
import re

import pytest
from hashlib import sha256
from unittest.mock import Mock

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


@pytest.mark.parametrize("revoke", [False, True], ids=["validator-only", "billing-revoked"])
def test_it_81_r2_s2_explain_recovery_without_billing_permission(
    revoke,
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
    clock = datetime.now(timezone.utc)
    monkeypatch.setattr(cycles, "now", lambda: clock)

    def memberships():
        with store.connection() as db:
            return [tuple(row) for row in db.execute(
                "SELECT * FROM entry_memberships ORDER BY rowid"
            )]

    def remove_billing():
        with store.connection() as db:
            assert db.execute(
                "DELETE FROM entry_memberships WHERE customer_account_id=? "
                "AND user_account_id=? AND role=?",
                (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value),
            ).rowcount == 1

    def submit():
        return billing_client.post(
            "/validation-cycles", params=account,
            headers={"Idempotency-Key": "it81-r2-s2-submit"},
            json={**account, "package_name": report.name, "xml_text": xml},
        )

    if not revoke:
        remove_billing()
    initial_roles = memberships()
    response = submit()
    assert memberships() == initial_roles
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

    assert datetime.fromisoformat(original["retention_deadline"]) == clock + timedelta(hours=1)
    if revoke:
        assert pending.get("purchase_url"), "Setup requires an initially authorized purchaser"
        remove_billing()
    else:
        assert "purchase_url" not in pending

    roles = memberships()
    assert billing_client.get("/credit-packages", params=account).status_code == 403
    clock += timedelta(minutes=5)
    recovery = submit()
    assert recovery.status_code == 402
    body = recovery.json()
    assert body["status"] == "pending"
    assert body["pending_submission_id"] == pending_id
    assert body["retention_deadline"] == original["retention_deadline"]
    assert "purchase_url" not in body
    assert "/credit-packages" not in recovery.text
    assert not ({"xml_text", "ciphertext", "nonce", "key"} & body.keys())
    assert retained() == original, "Recovery must not replace the report or extend retention"
    assert memberships() == roles
    assert billing_client.get("/credit-packages", params=account).status_code == 403
    denied = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-100"})
    assert denied.status_code == 403
    assert not provider.calls
    validate.assert_not_called()
    assert ledger.available_credits(ACCOUNT_ID) == 0
    assert retained() == original
    assert memberships() == roles

    for result in ([body] if revoke else [pending, body]):
        detail = " ".join(result["detail"].lower().split())
        assert re.search(r"\bbilling\b", detail), (
            "IT-81R2S2: explain that a billing user must purchase credits for this account"
        )
        assert re.search(r"\b(admin(?:istrator)?|authori[sz]ed|permission|authority|rights)\b", detail)
        assert re.search(r"\b(buy|purchase|add|obtain)\b", detail)
        assert re.search(r"\bcredits?\b", detail)
        assert re.search(r"\b(pending|saved|retained)\b", detail)
