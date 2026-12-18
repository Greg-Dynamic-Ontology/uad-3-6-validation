"""IT-81R1S2. Explain when pending retention is unavailable.

Use the IT-81R1S1 account and valid report with one unavailable prerequisite
per case. This validator has no billing role. No live credentials are needed.
"""
import pytest
import json
import re
from unittest.mock import Mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles


@pytest.mark.parametrize("case", [
    "no-policy", "disabled", "incomplete-policy", "no-key",
    "report-size-limit", "account-storage-limit",
])
def test_it_81_r1_s2_explain_when_pending_retention_is_unavailable(
    tmp_path, monkeypatch, case
):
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
    policy = {
        "enabled": True, "version": "it81-synthetic-v1", "retention_seconds": 3600,
        "max_report_bytes": 1024 * 1024, "max_account_bytes": 2 * 1024 * 1024,
    }
    assert 0 < len(content) <= policy["max_report_bytes"]
    key = AESGCM.generate_key(bit_length=256)
    if case == "no-policy":
        policy = None
    elif case == "disabled":
        policy["enabled"] = False
    elif case == "incomplete-policy":
        del policy["retention_seconds"]
    elif case == "no-key":
        key = None
    elif case == "report-size-limit":
        policy["max_report_bytes"] = len(content) - 1
    elif case == "account-storage-limit":
        policy["max_account_bytes"] = len(content) - 1
    monkeypatch.setattr(main.app.state, "pending_submission_policy", policy, raising=False)
    monkeypatch.setattr(main.app.state, "pending_submission_key", key, raising=False)
    provider = Mock()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    validate = Mock(side_effect=AssertionError("Paid validation started without credit"))
    monkeypatch.setattr(cycles.validation_service, "validate", validate)

    def financial_state():
        with CustomerValidationStore().connection() as db:
            return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
                    for table in ("cv_credit_lots", "cv_credit_history",
                                  "cv_validation_entitlements", "cv_cycles",
                                  "cv_pending_submissions", "cv_requests")}

    before = financial_state()
    assert not any(before.values())
    assert ledger.available_credits(account) == 0
    client = TestClient(main.app, base_url="https://testserver", follow_redirects=False)
    try:
        response = client.post(
            "/validation-cycles", params={"customer_account_id": account},
            headers={"Origin": "https://testserver", "Sec-Fetch-Site": "same-origin",
                     "Idempotency-Key": "it81-unavailable-001"},
            json={"customer_account_id": account, "package_name": report.name, "xml_text": xml},
        )
    finally:
        client.close()

    validate.assert_not_called()
    assert not provider.mock_calls
    assert financial_state() == before
    assert ledger.available_credits(account) == 0
    assert response.status_code == 402, f"Expected insufficient credits, got HTTP {response.status_code}"
    result = response.json()
    assert not ({"pending_submission_id", "retention_deadline", "ciphertext",
                 "nonce", "key", "xml_text"} & result.keys())
    assert result.get("status") != "pending"
    assert report.name not in response.text
    assert json.dumps(xml[:100])[1:-1] not in response.text
    detail = " ".join(result["detail"].lower().replace("’", "'").split())
    assert re.search(
        r"\b(?:not|never|cannot|can't|wasn't|isn't|won't|couldn't)\b.{0,35}"
        r"\b(?:save|retain|store)d?\b", detail
    ), f"IT-81R1S2 ({case}): explain that the report was not saved for resumption"
    assert re.search(r"\bcredits?\b", detail)
    assert re.search(r"\b(?:buy|purchase|add|obtain)\b", detail), (
        "Explain how to obtain credits"
    )
    assert re.search(r"\b(?:billing|administrator|admin|credit packages|account owner)\b", detail), (
        "Give the validator a purchase route or identify whom to contact"
    )
    assert re.search(
        r"\b(?:resubmit|re-submit|reupload|re-upload)\b|"
        r"\b(?:submit|upload|send)\b.{0,50}\bagain\b", detail
    ), "Tell the customer to submit the report again after credits are available"
