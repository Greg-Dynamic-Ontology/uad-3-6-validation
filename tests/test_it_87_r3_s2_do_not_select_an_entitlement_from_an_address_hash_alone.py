"""IT-87R3S2: matching subject addresses cannot authorize an allowance."""

from hashlib import sha256
import json
from unittest.mock import Mock
from xml.etree import ElementTree as ET

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


def test_it_87_r3_s2_do_not_select_an_entitlement_from_an_address_hash_alone(
    tmp_path, monkeypatch
):
    path = tmp_path / "it87-r3s2.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-r3s2-account"
    actor = "it87-r3s2-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-r3s2-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("r3s2-lot", account, "r3s2-test-payment", 2))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-r3s2-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    content = report.read_bytes()
    assert sha256(content).hexdigest() == case["report_sha256"], "Passing fixture changed"
    original = content.decode("utf-8-sig")

    def address_hash(xml):
        addresses = ET.fromstring(xml).findall(
            ".//{*}PROPERTY[@ValuationUseType='SubjectProperty']/{*}ADDRESS"
        )
        assert len(addresses) == 1
        fields = sorted(
            (field.tag.split("}")[-1], " ".join(field.text.casefold().split()))
            for field in addresses[0] if field.text and field.text.strip()
        )
        assert ("AddressLineText", "123 falling tree ct") in fields
        # Fixture comparison only. Never supply this digest as authorization.
        return sha256(json.dumps(fields).encode()).hexdigest()

    marker = "<AppraiserFileIdentifier>AA12345</AppraiserFileIdentifier>"
    assert original.count(marker) == 1
    other = original.replace(marker, marker.replace("AA12345", "BB67890"))
    revision = other.replace("241 Rapid Creek Ln", "241 Rapid Creek Lane", 1)
    assert len({original, other, revision}) == 3
    assert address_hash(original) == address_hash(other) == address_hash(revision)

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
        return detail["entitlement"]

    def snapshot():
        tables = ("cv_cycles", "cv_requests", "cv_submissions", "cv_attempts",
                  "cv_results", "cv_credit_lots", "cv_credit_history",
                  "cv_validation_entitlements", "cv_successor_cycles")
        with store.connection() as db:
            return {table: tuple(tuple(row) for row in db.execute(
                f"SELECT * FROM {table} ORDER BY rowid"
            )) for table in tables}

    try:
        assert ledger.available_credits(account) == 2
        first = accepted(submit("AA12345.xml", original, "purchase-a"))
        second = accepted(submit("BB67890.xml", other, "purchase-b"))
        assert first["entitlement_id"] != second["entitlement_id"]
        for grant in (first, second):
            assert grant["entitlement_id"]
            assert grant["completed_count"] == 1
            assert grant["remaining_included_validations"] == 10
        assert ledger.available_credits(account) == 0
        before = snapshot()
        validate = Mock(wraps=engine.validate)
        monkeypatch.setattr(engine, "validate", validate)

        # Even a matching filename and file identifier cannot replace the link.
        unlinked = submit("BB67890.xml", revision, "unlinked")
        assert unlinked.status_code == 402, unlinked.text
        validate.assert_not_called()
        assert snapshot() == before, "Unlinked submission changed paid validation state"

        link = {"entitlement_id": second["entitlement_id"]}
        with store.connection() as db:
            assert db.execute("DELETE FROM entry_memberships").rowcount == 1
        denied = submit("BB67890.xml", revision, "revoked", **link)
        assert denied.status_code == 403, denied.text
        validate.assert_not_called()
        assert snapshot() == before, "Revoked validator changed paid validation state"

        with store.connection() as db:
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                       (account, actor, "validator", 1))
        updated = accepted(submit("BB67890.xml", revision, "linked", **link))
        validate.assert_called_once()
        assert updated["entitlement_id"] == second["entitlement_id"]
        assert updated["completed_count"] == 2
        assert updated["remaining_included_validations"] == 9
        assert ledger.available_credits(account) == 0
        assert snapshot()["cv_credit_history"] == before["cv_credit_history"]
    finally:
        client.close()
