"""IT-87R3S3: versioned subject comparison for linked revisions."""

from hashlib import sha256
import json
from unittest.mock import Mock

from fastapi.testclient import TestClient

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services.validation import ValidationService


def test_it_87_r3_s3_compare_subject_property_addresses_consistently(
    tmp_path, monkeypatch
):
    path = tmp_path / "it87-r3s3.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setattr(main.app.state, "configuration_file",
                        cycles.ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    account = "it87-r3s3-account"
    actor = "it87-r3s3-validator"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (actor, "it87-r3s3-identity", "Validator", "13035550123", 1))
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (account, "IT87", 1))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                   (account, actor, "validator", 1))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("r3s3-lot", account, "r3s3-test-payment", 1))

    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": "it87-r3s3-identity"})
    engine = ValidationService()
    monkeypatch.setattr(cycles, "validation_service", engine)
    manifest = cycles.ROOT / "tests/fixtures/it_64/r2/s2/passing-case.json"
    case = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = manifest.parent / case["report_path"]
    content = report.read_bytes()
    assert sha256(content).hexdigest() == case["report_sha256"], "Passing fixture changed"
    original = content.decode("utf-8-sig")

    def change_subject(old, new):
        start = original.index('<PROPERTY ValuationUseType="SubjectProperty">')
        end = original.index("</ADDRESS>", start)
        address = original[start:end]
        assert address.count(old) == 1
        return original[:start] + address.replace(old, new) + original[end:]

    formatted = change_subject("123 Falling Tree Ct", "123  FALLING  tree Ct")
    assert formatted != original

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
        return detail["entitlement"], run["source_sha256"]

    def recorded(grant_id):
        with store.connection() as db:
            rows = db.execute(
                "SELECT * FROM cv_validation_entitlements WHERE entitlement_id=? AND account_id=?",
                (grant_id, account),
            ).fetchall()
            assert len(rows) == 1
            return dict(rows[0])

    try:
        first, digest = accepted(submit(report.name, original, "initial"))
        assert digest == sha256(original.encode()).hexdigest()
        assert first["completed_count"] == 1
        grant_id = first["entitlement_id"]
        link = {"entitlement_id": grant_id}
        before = recorded(grant_id)
        assert ledger.available_credits(account) == 0
        validate = Mock(wraps=engine.validate)
        monkeypatch.setattr(engine, "validate", validate)

        # Probe continuity before paid execution, including newly supplied fields.
        changes = {
            "street": ("123 Falling Tree Ct", "125 Falling Tree Ct"),
            "locality": ("Treeville", "Oakville"),
            "region": (">VA<", ">NC<"),
            "postal": (">12345<", ">12346<"),
            "unit": ("<CityName>", "<AddressUnitIdentifier>2B</AddressUnitIdentifier><CityName>"),
            "country": ("<CountyName>", "<CountryCode>CA</CountryCode><CountyName>"),
        }
        for field, pair in changes.items():
            response = submit(report.name, change_subject(*pair), field, **link)
            assert response.status_code == 409, (field, response.text)
            assert "subject address" in response.json()["detail"].lower(), field
            validate.assert_not_called()
            assert recorded(grant_id) == before

        with store.connection() as db:
            assert db.execute("DELETE FROM entry_memberships").rowcount == 1
        denied = submit(report.name, formatted, "unauthorized", **link)
        assert denied.status_code == 403, denied.text
        validate.assert_not_called()
        assert recorded(grant_id) == before
        with store.connection() as db:
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                       (account, actor, "validator", 1))

        revised, revised_digest = accepted(submit(report.name, formatted, "formatted", **link))
        validate.assert_called_once()
        assert revised_digest == sha256(formatted.encode()).hexdigest() != digest
        assert revised["entitlement_id"] == grant_id
        assert revised["completed_count"] == 2
        assert revised["remaining_included_validations"] == 9
        assert ledger.available_credits(account) == 0

        after = recorded(grant_id)
        required = {"address_normalization_version", "subject_address_hash"}
        missing = sorted(required.difference(before))
        assert not missing, f"IT-87R3S3: missing durable entitlement evidence: {missing}"
        version = before["address_normalization_version"]
        fingerprint = before["subject_address_hash"]
        assert version is not None and str(version).strip()
        assert isinstance(fingerprint, str) and fingerprint.strip()
        assert fingerprint not in (digest, revised_digest)
        assert after["address_normalization_version"] == version
        assert after["subject_address_hash"] == fingerprint
    finally:
        client.close()
