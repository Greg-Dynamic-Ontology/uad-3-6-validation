"""IT-81R3S2. Explicitly resume one retained version without another upload."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import account_cycle_validation as cycles, validation
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("chosen", [0, 1], ids=["first-version", "second-version"])
def test_it_81_r3_s2_resume_the_exact_pending_report(
    billing_client, tmp_path, monkeypatch, chosen,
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

    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    raw = report.read_bytes()
    assert sha256(raw).hexdigest() == case["report_sha256"]
    original = raw.decode("utf-8-sig")
    # Same property and filename, distinct XML bytes even after whitespace trimming.
    end = original.rindex("</")
    versions = [original, original[:end] + "<!-- IT81 revision -->" + original[end:]]
    account = {"customer_account_id": ACCOUNT_ID}
    ids = []
    for index, xml in enumerate(versions):
        response = billing_client.post(
            "/validation-cycles", params=account,
            headers={"Idempotency-Key": f"it81-r3-s2-upload-{index}"},
            json={**account, "package_name": report.name, "xml_text": xml},
        )
        assert response.status_code == 402
        assert response.json()["status"] == "pending"
        ids.append(response.json()["pending_submission_id"])
    assert ids[0] != ids[1]

    def retained(identifier):
        with store.connection() as db:
            row = db.execute(
                "SELECT * FROM cv_pending_submissions WHERE pending_submission_id=?",
                (identifier,),
            ).fetchone()
            assert row is not None
            return dict(row)

    for identifier, xml in zip(ids, versions):
        row = retained(identifier)
        assert row["customer_account_id"] == ACCOUNT_ID and row["actor_id"] == USER_ID
        assert row["status"] == "pending"
        assert datetime.fromisoformat(row["retention_deadline"]) > clock
        assert row["content_sha256"] == sha256(xml.encode()).hexdigest()
        aad = json.dumps(
            [ACCOUNT_ID, identifier, row["content_sha256"], row["retention_deadline"]],
            separators=(",", ":"),
        ).encode()
        assert AESGCM(key).decrypt(row["nonce"], row["ciphertext"], aad) == xml.encode()

    target, other = ids[chosen], ids[1 - chosen]
    untouched = retained(other)
    expected = versions[chosen].encode()
    digest = sha256(expected).hexdigest()
    quantity = 2
    kind = "introductory_credits_granted"
    with store.connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("grant-81", ACCOUNT_ID, f"signup:{USER_ID}", quantity))
        cycles.CreditRepository(db).record(
            kind=kind, customer_account_id=ACCOUNT_ID, quantity=quantity,
            lot_id="grant-81", source="signup", invitation_id=None,
            onboarding_event=f"signup:{USER_ID}", offer_version="synthetic-grant-v1",
        )

    assert ledger.available_credits(ACCOUNT_ID) == quantity
    with store.connection() as db:
        assert not db.execute("SELECT 1 FROM cv_cycles").fetchone()

    schema = Mock(wraps=validation.validate_uad36_xml_bytes)
    evaluate = Mock(wraps=validation.evaluate_required_data)
    calls = Mock()
    calls.attach_mock(schema, "schema")
    calls.attach_mock(evaluate, "evaluate")
    monkeypatch.setattr(validation, "validate_uad36_xml_bytes", schema)
    monkeypatch.setattr(validation, "evaluate_required_data", evaluate)

    # Proposed explicit action. The client supplies no XML, hash, or price.
    resumed = billing_client.post(
        f"/pending-submissions/{target}/resume", params=account, json=account,
        headers={"Idempotency-Key": f"it81-r3-s2-resume-{chosen}"},
    )
    assert resumed.status_code in (200, 201), (
        f"IT-81R3S2: authorized resumption of a funded, intact pending report "
        f"must return a validation cycle, received HTTP {resumed.status_code}"
    )
    cycle_id = resumed.json()["validation_cycle_id"]
    assert cycle_id
    schema.assert_called_once()
    assert schema.call_args.kwargs["xml_bytes"] == expected
    evaluate.assert_called_once()
    assert [c[0] for c in calls.mock_calls] == ["schema", "evaluate"]

    # Read back the durable association independently of the POST response.
    view = billing_client.get(f"/validation-cycles/{cycle_id}", params=account)
    assert view.status_code == 200
    detail = view.json()
    result = detail["current_result"]
    assert result["pending_submission_id"] == target
    run = result["validation_run"]
    assert run["source_sha256"] == digest
    assert run["schema"]["well_formed"] is True
    assert run["schema"]["schema_valid"] is True
    assert run["coverage"]["complete"] is True
    assert result["passed"] is True
    usage = detail["entitlement"]
    assert usage["policy_id"] == "IT-87"
    assert usage["completed_count"] == 1
    assert usage["remaining_included_validations"] == 10
    assert ledger.available_credits(ACCOUNT_ID) == quantity - 1
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM cv_cycles").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM cv_validation_entitlements").fetchone()[0] == 1
    assert retained(other) == untouched
