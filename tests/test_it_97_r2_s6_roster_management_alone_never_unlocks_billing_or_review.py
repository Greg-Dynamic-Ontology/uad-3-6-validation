"""IT-97R2S6: Roster management alone never unlocks billing or review."""

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("persona", ["amc_administrator", "lender_administrator"])
@pytest.mark.parametrize("activity", ["read_report", "purchase_credits"])
def test_roster_management_alone_never_unlocks_billing_or_review(
    billing_client, monkeypatch, tmp_path, persona, activity,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO entry_users VALUES ('owner-A', 'identity-A', 'Owner', '12025550123', 1)")
        db.execute("INSERT INTO entry_accounts VALUES ('A', 'Private client A', 1)")
        db.execute("INSERT INTO entry_memberships VALUES ('A', 'owner-A', 'owner', 1)")
        db.execute("""INSERT INTO customer_signup_accounts
                      VALUES ('owner-A', 'A', 'company', '{}', CURRENT_TIMESTAMP)""")
        db.execute("INSERT INTO persona_assignments VALUES (?, ?, 'A', 1)", (USER_ID, persona))
        db.executemany("INSERT INTO account_permission_grants VALUES (?, 'A', ?, 1)",
                       [(USER_ID, "manage_roster"), (USER_ID, "manage_sponsorship")])
        db.execute("""INSERT INTO account_validation_cycles
                      VALUES ('private-cycle', 'A', 'passed-and-closed')""")

    client = {"client_account_id": "A"}
    assert billing_client.get("/account/roster", params=client).status_code == 200
    before = business_state(store)
    account = {"customer_account_id": "A"}
    if activity == "read_report":
        responses = [
            billing_client.get("/account/reports", params=client),
            billing_client.get("/validation-cycles/private-cycle", params=account),
        ]
    else:
        headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
        responses = [
            billing_client.post("/credit-quotes", headers=headers,
                                json={**account, "package_id": "uad-credits-100"}),
            billing_client.post("/credit-checkouts", headers=headers,
                                json={**account, "quote_id": "private-quote"}),
        ]

    for response in responses:
        assert response.status_code == 403, response.text
        assert set(response.json()) == {"detail"}
        for marker in ("Private client A", "private-cycle", "passed-and-closed", "private-quote"):
            assert marker not in response.text
    assert business_state(store) == before
