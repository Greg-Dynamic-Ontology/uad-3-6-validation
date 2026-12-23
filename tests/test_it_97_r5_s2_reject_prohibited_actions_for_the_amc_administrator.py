"""IT-97R5S2: Reject prohibited actions for the AMC administrator."""
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.services.account_cycle_validation import CycleStore, ROOT
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "duplicate_membership", "change_lender_roster", "charge_other_client",
    "unfunded_amc", "read_personal", "read_other_client", "adjust_credit_ledger", "issue_refund",
])
def test_reject_prohibited_actions_for_the_amc_administrator(
    action, billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    def sign_in(identity):
        monkeypatch.setattr(entry, "_verified_identity",
                            lambda request: {"id": identity, "email_verified": True})

    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    cycles = CycleStore()
    store = cycles.store
    assert store.path.parent == tmp_path.resolve()
    cycles.initialize()
    with store.connection() as db:
        db.execute("INSERT INTO persona_assignments VALUES (?, 'amc_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'reviewer', 1)", (ACCOUNT_ID, USER_ID))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)",
                       [(USER_ID, ACCOUNT_ID, p) for p in ("manage_roster", "manage_sponsorship")])
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        for account in (ACCOUNT_ID, "lender", "personal"):
            owner = "owner-" + account
            if account != ACCOUNT_ID:
                db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)", (account, "Private " + account))
                db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 3)",
                           ("lot-" + account, account, "payment-" + account))
            db.execute("INSERT INTO entry_users VALUES (?, ?, ?, '12025550123', 1)", (owner, owner, owner))
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'owner', 1)", (account, owner))
            db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, ?, '{}', CURRENT_TIMESTAMP)",
                       (owner, account, "solo" if account == "personal" else "company"))
        db.executemany("INSERT INTO entry_memberships VALUES ('personal', 'owner-personal', ?, 1)",
                       [(role,) for role in ("validator", "reviewer")])
        db.execute("INSERT INTO appraiser_verifications VALUES ('personal','0009752','CO',CURRENT_DATE,'private-asc')")
        db.executemany("""INSERT INTO roster_memberships VALUES
            (?, ?, 'personal', '0009752', 'CO', 'active', CURRENT_TIMESTAMP, NULL)""",
            [("amc-link", ACCOUNT_ID), ("lender-link", "lender")])

    assert cycles.available_credits(ACCOUNT_ID) == 0
    assert cycles.available_credits("personal") == cycles.available_credits("lender") == 3
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    payload = {"package_name": report.name, "xml_text": report.read_text(encoding="utf-8-sig")}
    markers = ["Private personal", "Private lender", "private-asc", "payment-personal", "payment-lender"]
    if action.startswith("read_"):
        sign_in("owner-personal")
        personal = {"customer_account_id": "personal"}
        if action == "read_other_client":
            payload["roster_membership_id"] = "lender-link"
        created = billing_client.post("/validation-cycles", params=personal, headers=headers,
                                      json={**personal, **payload})
        assert created.status_code == 201, created.text[:200]
        url = "/validation-cycles/" + created.json()["validation_cycle_id"]
        result = billing_client.get(url, params=personal).json()["current_result"]
        markers.append(result["validation_result_id"])

    sign_in(IDENTITY_ID)
    before = business_state(store)
    expected = {403}
    if action == "change_lender_roster":
        response = billing_client.post("/account/roster/lender-link/end", headers=headers,
                                       json={"client_account_id": "lender"})
    elif action == "duplicate_membership":
        expected.add(409)
        response = billing_client.post("/account/roster", headers=headers, json={
            "client_account_id": ACCOUNT_ID, "license_number": "0009752", "issuing_state": "CO",
        })
    elif action in ("charge_other_client", "unfunded_amc"):
        account = {"customer_account_id": "lender" if action == "charge_other_client" else "personal"}
        link = "lender-link" if action == "charge_other_client" else "amc-link"
        response = billing_client.post("/validation-cycles", headers=headers, params=account,
                                       json={**account, **payload, "roster_membership_id": link})
    elif action.startswith("read_"):
        expected.add(404)
        response = billing_client.get(url, params={"customer_account_id": ACCOUNT_ID})
        direct = billing_client.get(url, params=personal)
        assert direct.status_code == 403
        assert all(marker not in direct.text for marker in markers)
    else:
        # Follow R2S3: exercise the real administrative guard without invoking a provider.
        probe = FastAPI()

        @probe.post("/protected")
        def protected(request: Request):
            entry.require_account_permission(request, customer_account_id=ACCOUNT_ID, permission=action)
            pytest.fail("AMC billing authority reached a protected financial operation")

        with TestClient(probe) as client:
            response = client.post("/protected")

    assert business_state(store) == before
    assert all(marker not in response.text for marker in markers)
    assert response.status_code in expected, response.text[:200]
