"""IT-87R3S1: preserve appraisal identity and the evidence for each XML version."""

from hashlib import sha256
import json
import re

import pytest

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


@pytest.mark.parametrize("renamed", [False, True], ids=["changed-xml", "changed-xml-and-filename"])
def test_it_87_r3_s1_accept_changed_xml_for_the_explicitly_identified_appraisal(
    tmp_path, monkeypatch, renamed
):
    path = tmp_path / "it87-r3s1.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-r3s1-account"
    actor = "it87-r3s1-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-r3s1-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("r3s1-lot", account, "r3s1-test-payment", 1))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-r3s1-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    content = report.read_bytes()
    assert sha256(content).hexdigest() == case["report_sha256"], "Passing fixture changed"
    original = content.decode("utf-8-sig")
    draft, count = re.subn(
        r"<AppraisalReportEffectiveDate>[^<]+</AppraisalReportEffectiveDate>",
        "", original,
    )
    assert count == 1 and draft != original
    revised_name = "revised-appraisal.xml" if renamed else report.name
    params = {"customer_account_id": account}
    client = TestClient(main.app)

    def submit(name, xml, key, **link):
        response = client.post(
            "/validation-cycles", params=params,
            json=dict(**params, package_name=name, xml_text=xml, **link),
            headers={"Idempotency-Key": key},
        )
        assert response.status_code in (200, 201), response.text
        return response.json()["validation_cycle_id"]

    def read(cycle):
        response = client.get(f"/validation-cycles/{cycle}", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    def finances():
        with store.connection() as db:
            return tuple(tuple(row) for row in db.execute(
                "SELECT * FROM cv_credit_history ORDER BY event_id"
            ))

    def evidence(result):
        with store.connection() as db:
            submission = db.execute(
                "SELECT document, content FROM cv_submissions WHERE submission_id=?",
                (result["validation_submission_id"],),
            ).fetchone()
            saved_result = db.execute(
                "SELECT document FROM cv_results WHERE result_id=?",
                (result["validation_result_id"],),
            ).fetchone()
            return submission[0], submission[1], saved_result[0]

    try:
        first = submit(report.name, draft, "draft")
        before = read(first)
        assert before["cycle"]["state"] == "open"
        initial = before["current_result"]
        assert initial["actionable"] and not initial["passed"]
        assert any(f.get("rule_id") == "UAD1257" for f in initial["findings"])
        previous = evidence(initial)
        assert previous[1] == draft.encode()
        assert json.loads(previous[0])["integrity_digest"] == sha256(previous[1]).hexdigest()
        usage = before["entitlement"]
        grant = usage["entitlement_id"]
        assert grant and usage["remaining_included_validations"] == 10
        history = finances()
        assert history and ledger.available_credits(account) == 0

        second = submit(revised_name, original, "revision", entitlement_id=grant)
        assert second == first, "An eligible correction must stay in the open cycle"
        after = read(second)
        assert after["entitlement"]["entitlement_id"] == grant
        assert after["entitlement"]["completed_count"] == 2
        assert after["entitlement"]["remaining_included_validations"] == 9
        assert ledger.available_credits(account) == 0 and finances() == history
        revised = after["current_result"]
        assert revised["actionable"] and revised["passed"]
        for field in ("validation_submission_id", "validation_attempt_id",
                      "validation_result_id", "validation_run_id"):
            assert revised[field] and revised[field] != initial[field]
        assert evidence(initial) == previous, "Original XML or result was overwritten"
        document, xml_bytes, result_json = evidence(revised)
        submission = json.loads(document)
        assert xml_bytes == original.encode()
        digest = sha256(xml_bytes).hexdigest()
        assert submission["integrity_digest"] == digest
        assert digest != initial["validation_run"]["source_sha256"]
        assert submission["report_id"] == json.loads(previous[0])["report_id"]
        assert json.loads(result_json) == revised
        run = revised["validation_run"]
        assert run["source_sha256"] == digest and run["package_name"] == revised_name
        assert run["schema"]["schema_valid"] and run["coverage"]["complete"]
        assert submission["package_name"] == revised_name, (
            "IT-87R3S1: the stored submission must identify the same uploaded filename "
            f"as its validation run. Expected {revised_name}, got {submission['package_name']}."
        )
    finally:
        client.close()
