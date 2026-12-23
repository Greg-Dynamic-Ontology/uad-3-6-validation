"""IT-97R4S11: Allow authorized actions for the appraiser."""

import pytest
from lxml import etree

from app.services.account_cycle_validation import CycleStore, ROOT
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("action", ["read_personal_findings", "resubmit_corrected_report", "sponsor_billed"])
def test_allow_authorized_actions_for_the_appraiser(action, billing_client, tmp_path, monkeypatch):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    cycles = CycleStore()
    assert cycles.store.path.parent == tmp_path.resolve()
    cycles.initialize()
    with cycles.store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, 'solo', '{}', CURRENT_TIMESTAMP)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])
        db.execute("INSERT INTO appraiser_verifications VALUES (?, '0009711', 'CO', CURRENT_DATE, 'asc-9711')",
                   (ACCOUNT_ID,))
        db.execute("INSERT INTO entry_accounts VALUES ('sponsor', 'Client', 1)")
        db.execute("""INSERT INTO roster_memberships VALUES
                      ('link-97', 'sponsor', ?, '0009711', 'CO', 'active', CURRENT_TIMESTAMP, NULL)""",
                   (ACCOUNT_ID,))
        for account in (ACCOUNT_ID, "sponsor"):
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 3)",
                       (f"lot-{account}", account, f"payment-{account}"))

    personal, = cycles.store.accounts_for_user(USER_ID)
    assert personal["customer_account_id"] == ACCOUNT_ID and len(personal["roles"]) == 4
    report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    corrected = report.read_text(encoding="utf-8-sig")
    account = {"customer_account_id": ACCOUNT_ID}
    payload = {**account, "package_name": report.name, "xml_text": corrected}
    if action == "sponsor_billed":
        payload["roster_membership_id"] = "link-97"
    else:
        root = etree.fromstring(corrected.encode())
        city, = root.xpath(".//m:PROPERTY[@ValuationUseType='SubjectProperty']/m:ADDRESS/m:CityName",
                           namespaces={"m": etree.QName(root).namespace})
        if action == "read_personal_findings":
            city.getparent().remove(city)
        else:
            # Correct a report field without changing the IT-87 property fingerprint.
            date, = root.xpath(".//m:AppraisalReportEffectiveDate", namespaces={"m": etree.QName(root).namespace})
            date.text = "invalid-date"
        payload["xml_text"] = etree.tostring(root, encoding="unicode")

    headers = {"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"}
    started = billing_client.post("/validation-cycles", params=account, json=payload,
                                  headers={**headers, "Idempotency-Key": f"start-{action}"})
    assert started.status_code == 201, started.text[:250]
    cycle_id = started.json()["validation_cycle_id"]
    url = f"/validation-cycles/{cycle_id}"
    if action == "sponsor_billed":
        assert cycles.available_credits("sponsor") == 2
        assert cycles.available_credits(ACCOUNT_ID) == 3
        assert cycles.detail(cycle_id, ACCOUNT_ID)["current_result"]["roster_membership_id"] == "link-97"
        return

    saved = cycles.detail(cycle_id, ACCOUNT_ID)
    first = saved["current_result"]
    assert saved["cycle"]["state"] == "open" and first["findings"]
    if action == "read_personal_findings":
        response = billing_client.get(url, params=account)
        assert response.status_code == 200
        assert response.json()["current_result"]["findings"] == first["findings"]
        return

    balance = cycles.available_credits(ACCOUNT_ID)
    city.getparent().remove(city)
    conflict = billing_client.post(f"{url}/resubmit", params=account,
                                   headers={**headers, "Idempotency-Key": "changed-address-9711"},
                                   json={**payload, "xml_text": etree.tostring(root, encoding="unicode")})
    assert conflict.status_code == 409
    assert cycles.detail(cycle_id, ACCOUNT_ID)["current_result"] == first
    response = billing_client.post(f"{url}/resubmit", params=account,
                                   headers={**headers, "Idempotency-Key": "correct-9711"},
                                   json={**payload, "xml_text": corrected})
    assert response.status_code in (200, 201), response.text[:250]
    latest = cycles.detail(cycle_id, ACCOUNT_ID)["current_result"]
    assert latest["validation_result_id"] != first["validation_result_id"]
    assert latest["validation_cycle_id"] == cycle_id
    assert cycles.available_credits(ACCOUNT_ID) == balance
