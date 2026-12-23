"""IT-97R4S12: Reject prohibited actions for the appraiser."""

import pytest

from app.services.account_cycle_validation import CreditRepository, CycleStore, ROOT
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "self_verify", "repeat_roster_grant", "edit_history", "charge_ended_sponsorship", "close_sponsor",
])
def test_reject_prohibited_actions_for_the_appraiser(action, billing_client, tmp_path, monkeypatch):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    cycles = CycleStore()
    store = cycles.store
    assert store.path.parent == tmp_path.resolve()
    cycles.initialize()
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, 'solo', '{}', CURRENT_TIMESTAMP)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])
        db.execute("INSERT INTO appraiser_verifications VALUES (?, '0009712', 'CO', CURRENT_DATE, 'private-asc')",
                   (ACCOUNT_ID,))
        db.execute("INSERT INTO cv_credit_lots VALUES ('initial', ?, ?, 7)", (ACCOUNT_ID, f"signup:{USER_ID}"))
        CreditRepository(db).record(kind="introductory_credits_granted", source="signup",
                                    customer_account_id=ACCOUNT_ID, lot_id="initial", quantity=7,
                                    onboarding_event=f"signup:{USER_ID}", offer_version="offer-97",
                                    license_number="0009712", issuing_state="CO")
        db.execute("INSERT INTO entry_accounts VALUES ('sponsor', 'Private sponsor', 1)")
        db.execute("INSERT INTO cv_credit_lots VALUES ('private-lot', 'sponsor', 'private-payment', 5)")
        # The same client ended a previous membership. Its replacement must not revive the old ID.
        db.executemany("""INSERT INTO roster_memberships VALUES
                          (?, 'sponsor', ?, '0009712', 'CO', ?, '2025-01-01', ?)""",
                       [("old-link", ACCOUNT_ID, "ended", "2025-01-02"),
                        ("active-link", ACCOUNT_ID, "active", None)])

    personal, = store.accounts_for_user(USER_ID)
    assert personal["customer_account_id"] == ACCOUNT_ID and len(personal["roles"]) == 4
    assert cycles.available_credits("sponsor") == 5
    own = {"customer_account_id": ACCOUNT_ID}
    headers = {"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"}
    if action in ("edit_history", "charge_ended_sponsorship"):
        report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
        payload = {**own, "package_name": report.name, "xml_text": report.read_text(encoding="utf-8-sig")}
    if action == "edit_history":
        created = billing_client.post("/validation-cycles", params=own, headers=headers, json=payload)
        assert created.status_code == 201, created.text[:200]
        url = "/validation-cycles/" + created.json()["validation_cycle_id"]
        result = billing_client.get(url, params=own).json()["current_result"]
        assert result["validation_result_id"]

    before = business_state(store)
    expected = {403}
    if action == "self_verify":
        response = billing_client.post("/account/appraiser-registration", params=own, headers=headers,
                                       data={"license_number": "9999999", "verified": "true"})
        expected = {400, 403, 422}
    elif action == "repeat_roster_grant":
        response = billing_client.post("/account/roster", headers=headers, json={
            "client_account_id": "sponsor", "license_number": "0009712", "issuing_state": "CO",
            "grant_credits": 7,
        })
        expected = {403, 422}
    elif action == "edit_history":
        response = billing_client.patch(url, params=own, headers=headers, json={"findings": [], "passed": True})
        expected = {403, 405}  # The existing detail resource can be read-only.
        assert result["validation_result_id"] not in response.text
    elif action == "charge_ended_sponsorship":
        response = billing_client.post("/validation-cycles", params=own, headers=headers,
                                       json={**payload, "roster_membership_id": "old-link"})
    else:
        # Proposed API for the existing account closure operation.
        response = billing_client.post("/account/close", headers=headers, json={"customer_account_id": "sponsor"})

    assert business_state(store) == before
    for marker in ("Private sponsor", "private-asc", "private-lot", "private-payment", "active-link"):
        assert marker not in response.text
    assert response.status_code in expected, response.text[:200]
