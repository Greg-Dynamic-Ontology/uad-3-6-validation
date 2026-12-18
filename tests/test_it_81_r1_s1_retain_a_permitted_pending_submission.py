"""IT-81R1S1. Retain a permitted pending submission.

Proposed contract: retain HTTP 402 and return pending_submission_id, status,
and a customer explanation in detail. Use server-only app state for the
approved policy and AES-GCM key. The temporary SQLite row stores ciphertext
including its tag, a nonce and authenticated metadata. No production defaults.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from unittest.mock import Mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles


def test_it_81_r1_s1_retain_a_permitted_pending_submission(tmp_path, monkeypatch):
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
    validate = Mock(side_effect=AssertionError("Paid validation started without credit"))
    monkeypatch.setattr(cycles.validation_service, "validate", validate)

    def financial_state():
        with CustomerValidationStore().connection() as db:
            return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
                    for table in ("cv_credit_lots", "cv_credit_history",
                                  "cv_validation_entitlements", "cv_cycles")}

    before = financial_state()
    assert not any(before.values())
    assert ledger.available_credits(account) == 0
    client = TestClient(main.app, base_url="https://testserver", follow_redirects=False)
    try:
        started = datetime.now(timezone.utc)
        response = client.post(
            "/validation-cycles", params={"customer_account_id": account},
            headers={"Origin": "https://testserver", "Sec-Fetch-Site": "same-origin",
                     "Idempotency-Key": "it81-retain-001"},
            json={"customer_account_id": account, "package_name": report.name, "xml_text": xml},
        )
        finished = datetime.now(timezone.utc)
    finally:
        client.close()

    validate.assert_not_called()
    assert financial_state() == before
    assert ledger.available_credits(account) == 0
    assert response.status_code == 402, f"Expected insufficient credits, got HTTP {response.status_code}"
    result = response.json()
    pending_id = result.get("pending_submission_id")
    assert isinstance(pending_id, str) and pending_id.strip(), (
        "IT-81R1S1: approved retention requires a durable pending submission ID. "
        "A generic insufficient-credit refusal does not preserve the report."
    )
    assert result["status"] == "pending"
    detail = result["detail"].lower()
    assert "credit" in detail
    assert re.search(r"\b(saved|retained|pending)\b", detail)
    assert re.search(r"\b(validation|execution)\b.{0,35}\b(not|never)\b.{0,15}\b(started|begun|start|begin)\b", detail)
    assert json.dumps(xml[:100])[1:-1] not in json.dumps(result)
    for field in ("xml_text", "ciphertext", "nonce", "key"):
        assert field not in result

    # Read through a fresh connection after the submitting client has closed.
    with CustomerValidationStore().connection() as db:
        rows = db.execute(
            "SELECT pending_submission_id, customer_account_id, status, content_sha256, "
            "retention_deadline, nonce, ciphertext FROM cv_pending_submissions"
        ).fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["pending_submission_id"] == pending_id
    assert row["customer_account_id"] == account
    assert row["status"] == "pending"
    assert row["content_sha256"] == digest
    deadline = datetime.fromisoformat(row["retention_deadline"])
    assert deadline.utcoffset() is not None
    assert started.timestamp() + 3600 - 1 <= deadline.timestamp() <= finished.timestamp() + 3600 + 1

    # Bind the report to its owner, identity, exact content and deadline.
    aad = json.dumps([account, pending_id, digest, row["retention_deadline"]],
                     separators=(",", ":")).encode("utf-8")
    assert len(row["nonce"]) == 12
    assert content not in row["ciphertext"]
    recovered = AESGCM(key).decrypt(row["nonce"], row["ciphertext"], aad)
    assert sha256(recovered).hexdigest() == digest
    assert recovered == content
