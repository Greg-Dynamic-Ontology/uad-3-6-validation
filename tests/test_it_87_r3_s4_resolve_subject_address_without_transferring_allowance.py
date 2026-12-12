"""IT-87R3S4: require continuity before an included revision can run."""

from hashlib import sha256
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


@pytest.mark.parametrize("case", ["two-subjects", "correction"])
def test_it_87_r3_s4_resolve_subject_address_without_transferring_allowance(
    tmp_path, monkeypatch, case
):
    path = tmp_path / "it87-r3s4.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-r3s4-account"
    actor = "it87-r3s4-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-r3s4-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("r3s4-lot", account, "r3s4-test-payment", 2))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-r3s4-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    fixture = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / fixture["report_path"]
    content = report.read_bytes()
    assert sha256(content).hexdigest() == fixture["report_sha256"], "Passing fixture changed"
    original = content.decode("utf-8-sig")

    subject = '<PROPERTY ValuationUseType="SubjectProperty">'
    assert original.count(subject) == 1
    start = original.index("<ADDRESS>", original.index(subject))
    end = original.index("</ADDRESS>", start) + len("</ADDRESS>")
    address = original[start:end]
    assert address.count("123 Falling Tree Ct") == 1
    changed = address.replace("123 Falling Tree Ct", "125 Falling Tree Ct")
    prefix, suffix = original[:start], original[end:]
    cases = {
        "missing": prefix + suffix,
        "changed": prefix + changed + suffix,
        "ambiguous": prefix + address + changed + suffix,
        "two-subjects": original.replace(subject, subject + "</PROPERTY>" + subject, 1),
    }
    corrected = original.replace("241 Rapid Creek Ln", "241 Rapid Creek Lane", 1)
    assert corrected != original and address in corrected

    client = TestClient(main.app)
    params = {"customer_account_id": account}

    def submit(name, xml, key, **link):
        return client.post(
            "/validation-cycles", params=params,
            json=dict(**params, package_name=name, xml_text=xml, **link),
            headers={"Idempotency-Key": key},
        )

    def accepted(response):
        assert response.status_code in (200, 201), response.text
        cycle = response.json()["validation_cycle_id"]
        result = client.get(f"/validation-cycles/{cycle}", params=params)
        assert result.status_code == 200, result.text
        detail = result.json()
        assert detail["current_result"]["actionable"]
        assert detail["current_result"]["validation_run"]["schema"]["schema_valid"]
        run = detail["current_result"]["validation_run"]
        return cycle, detail["entitlement"], run["source_sha256"]

    def rows(table):
        with store.connection() as db:
            return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]

    def paid_state():
        # Allow separate audit entries for refusals, never paid execution or transfer.
        return {table: rows(table) for table in (
            "cv_validation_entitlements", "cv_credit_lots", "cv_credit_history",
            "cv_successor_cycles", "cv_attempts", "cv_submissions", "cv_results",
        )}

    try:
        first, grant, digest = accepted(submit(report.name, original, "initial"))
        assert digest == sha256(original.encode()).hexdigest()
        assert grant["completed_count"] == 1
        assert grant["remaining_included_validations"] == 10
        assert ledger.available_credits(account) == 1  # Detect silent fallback charges.
        grant_id = grant["entitlement_id"]
        before = paid_state()
        assert len(before["cv_validation_entitlements"]) == 1
        initial = before["cv_validation_entitlements"][0]
        assert initial["initial_cycle_id"] == first
        assert initial["entitlement_id"] == grant_id
        assert initial["subject_address_hash"]
        validate = Mock(wraps=engine.validate)
        monkeypatch.setattr(engine, "validate", validate)
        problems = []

        for key, xml in cases.items():
            if (case == "two-subjects") != (key == "two-subjects"):
                continue
            response = submit(report.name, xml, key, entitlement_id=grant_id)
            if response.status_code != 409 or "address" not in response.text.casefold():
                problems.append(f"{key}: expected address conflict, got HTTP {response.status_code}")
            if validate.call_count:
                problems.append(f"{key}: validation started before continuity was established")
                validate.reset_mock()
            current = paid_state()
            modified = [name for name in before if current[name] != before[name]]
            if modified:
                problems.append(f"{key}: changed {modified}")
                break

        assert not problems, "IT-87R3S4: " + " | ".join(problems)
        assert ledger.available_credits(account) == 1
        if case == "two-subjects":
            return

        # Proposed correlation field identifies the rejected request, never an
        # approval. The corrected report must independently match the grant.
        previous_events = rows("cv_events")
        response = submit(report.name, corrected, "corrected", entitlement_id=grant_id,
                          clarifies_request_key="changed")
        second, usage, new_digest = accepted(response)
        validate.assert_called_once()
        assert new_digest == sha256(corrected.encode()).hexdigest() != digest
        assert usage["entitlement_id"] == grant_id
        assert usage["completed_count"] == 2
        assert usage["remaining_included_validations"] == 9
        assert ledger.available_credits(account) == 1
        for table in ("cv_validation_entitlements", "cv_credit_lots", "cv_credit_history"):
            assert rows(table) == before[table]
        submissions = rows("cv_submissions")
        assert len(submissions) == 2 and submissions[0] == before["cv_submissions"][0]
        assert submissions[1]["cycle_id"] == second
        assert json.loads(submissions[1]["document"])["report_id"] == json.loads(
            submissions[0]["document"]
        )["report_id"]

        # Proposed audit contract on the existing durable cycle event stream.
        events = rows("cv_events")
        assert events[:len(previous_events)] == previous_events
        approvals = [
            json.loads(row["document"]) for row in events[len(previous_events):]
            if row["kind"] == "address_clarification" and row["cycle_id"] == second
        ]
        assert len(approvals) == 1, (
            "IT-87R3S4: expected one audited address clarification for the accepted correction"
        )
        audit = approvals[0]
        assert audit["entitlement_id"] == grant_id
        assert audit["actor_id"] == actor
        assert audit["clarifies_request_key"] == "changed"
        assert audit["submission_id"] == submissions[1]["submission_id"]
        assert audit["effective_at"]
    finally:
        client.close()
