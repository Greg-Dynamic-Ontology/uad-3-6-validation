"""IT-97R6S2: Reject prohibited actions for the lender administrator."""
import pytest
from app.services.account_cycle_validation import CycleStore, ROOT
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "add_to_amc", "remove_from_amc", "charge_other_lender", "charge_amc",
    "redirect_to_appraiser", "read_amc_report", "read_personal_balance", "change_outcome",
])
def test_reject_prohibited_actions_for_the_lender_administrator(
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
        db.execute("INSERT INTO persona_assignments VALUES (?, 'lender_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'reviewer', 1)", (ACCOUNT_ID, USER_ID))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, ?, ?, 1)",
                       [(USER_ID, ACCOUNT_ID, p) for p in ("manage_roster", "manage_sponsorship")])
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        for account in (ACCOUNT_ID, "lender", "amc", "personal"):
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
            [("own-link", ACCOUNT_ID), ("amc-link", "amc"), ("lender-link", "lender")])

        db.execute("INSERT INTO cv_credit_lots VALUES ('own-lot', ?, 'own-payment', 3)", (ACCOUNT_ID,))
        if action == "add_to_amc":
            db.execute("DELETE FROM roster_memberships WHERE roster_membership_id='amc-link'")

    assert cycles.available_credits(ACCOUNT_ID) == cycles.available_credits("amc") == 3
    assert cycles.available_credits("personal") == cycles.available_credits("lender") == 3
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    payload = {"package_name": report.name, "xml_text": report.read_text(encoding="utf-8-sig")}

    personal = {"customer_account_id": "personal"}
    own = {"customer_account_id": ACCOUNT_ID}
    markers = ["Private personal", "Private lender", "Private amc", "private-asc",
               "payment-personal", "payment-lender", "payment-amc", "available-credit-balance"]
    if action in ("read_amc_report", "change_outcome", "redirect_to_appraiser"):
        sign_in("owner-personal")
        link = "amc-link" if action == "read_amc_report" else "own-link"
        created = billing_client.post("/validation-cycles", params=personal, headers=headers,
                                      json={**personal, **payload, "roster_membership_id": link})
        assert created.status_code == 201, created.text[:200]
        url = "/validation-cycles/" + created.json()["validation_cycle_id"]
        result = billing_client.get(url, params=personal).json()["current_result"]
        markers.append(result["validation_result_id"])
        assert cycles.available_credits("amc" if link == "amc-link" else ACCOUNT_ID) == 2

    sign_in(IDENTITY_ID)
    before = business_state(store)
    expected = {403}
    if action == "add_to_amc":
        response = billing_client.post("/account/roster", headers=headers, json={
            "client_account_id": "amc", "license_number": "0009752", "issuing_state": "CO",
        })
    elif action == "remove_from_amc":
        response = billing_client.post("/account/roster/amc-link/end", headers=headers,
                                       json={"client_account_id": "amc"})
    elif action == "redirect_to_appraiser":
        # Replay the lender-sponsored order without its roster link to bill the appraiser.
        assert cycles.available_credits("personal") == 3
        response = billing_client.post("/validation-cycles", params=personal, headers=headers,
                                       json={**personal, **payload})
        assert cycles.available_credits("personal") == 3
    elif action in ("charge_other_lender", "charge_amc"):
        target, membership = {
            "charge_other_lender": ("lender", "lender-link"),
            "charge_amc": ("amc", "amc-link"),
        }[action]
        account = {"customer_account_id": target}
        response = billing_client.post("/validation-cycles", params=account, headers=headers,
                                       json={**account, **payload, "roster_membership_id": membership})
    elif action == "read_amc_report":
        # Financing alone does not confer an AMC assignment.
        expected.add(404)
        response = billing_client.get(url, params=own, headers={"X-Financing-Lender": ACCOUNT_ID})
        direct = billing_client.get(url, params={"customer_account_id": "amc"})
        assert direct.status_code == 403
        assert all(marker not in direct.text for marker in markers)
    elif action == "read_personal_balance":
        response = billing_client.get("/credit-packages", params=personal)
    else:
        expected.add(405)  # The detail resource may be read-only.
        response = billing_client.patch(url, params=own, headers=headers,
                                        json={"passed": True, "findings": []})

    assert business_state(store) == before
    assert all(marker not in response.text for marker in markers)
    assert response.status_code in expected, response.text[:200]
