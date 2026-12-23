"""IT-97R4S5: Prevent individual account privileges from crossing boundaries."""

from unittest.mock import Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore, ROOT
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)
from tests.test_it_97_r2_s3_deny_unapproved_actions_even_by_direct_api_request import business_state


@pytest.mark.parametrize("action", [
    "read_report", "view_credit_ledger", "join_roster", "charge_client",
    "grant_credits", "approve_refund", "issue_refund", "override_finding",
    "restore_credit", "manage_access",
])
def test_prevent_individual_account_privileges_from_crossing_boundaries(
    action, billing_client, monkeypatch, tmp_path,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    CycleStore(store).initialize()
    with store.connection() as db:
        db.executemany("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       [(ACCOUNT_ID, USER_ID, role) for role in ("owner", "validator", "reviewer")])
        db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, ACCOUNT_ID))
        db.execute("""CREATE TABLE IF NOT EXISTS customer_signup_accounts (
            user_account_id TEXT PRIMARY KEY, customer_account_id TEXT UNIQUE,
            account_type TEXT, account_information TEXT, created_at TEXT)""")
        db.execute("INSERT INTO customer_signup_accounts VALUES (?, ?, 'solo', '{}', CURRENT_TIMESTAMP)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO appraiser_verifications VALUES (?, '000975', 'CO', CURRENT_DATE, 'asc-975')",
                   (ACCOUNT_ID,))
        db.execute("INSERT INTO entry_accounts VALUES ('other', 'Private appraiser', 1)")
        db.execute("INSERT INTO entry_accounts VALUES ('client', 'Private sponsor', 1)")
        db.execute("INSERT INTO account_validation_cycles VALUES ('hidden-cycle', 'other', 'passed-and-closed')")
        db.execute("INSERT INTO cv_credit_lots VALUES ('private-lot', 'client', 'private-payment', 5)")
        db.execute("""INSERT INTO roster_memberships VALUES
                      ('expired-link', 'client', ?, '000975', 'CO', 'ended', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                   (ACCOUNT_ID,))
    assert len(store.accounts_for_user(USER_ID)[0]["roles"]) == 4
    before = business_state(store)
    headers = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    own = {"customer_account_id": ACCOUNT_ID}
    if action == "read_report":
        response = billing_client.get("/validation-cycles/hidden-cycle",
                                      params={"customer_account_id": "other"})
    elif action == "join_roster":
        response = billing_client.post("/account/roster", headers=headers, json={
            "client_account_id": "client", "license_number": "000975", "issuing_state": "CO",
        })
    elif action == "charge_client":
        response = billing_client.post("/validation-cycles", params=own, headers=headers, json={
            **own, "roster_membership_id": "expired-link", "package_name": "private.xml",
            "xml_text": "<REPORT/>",
        })
    elif action == "manage_access":
        response = billing_client.post("/account/permissions", headers=headers, json={
            **own, "target_user_id": USER_ID, "permission": "test:manage_access",
        })
    else:
        # Exercise the production guard without exposing privileged operations in UAD.
        probe = FastAPI()
        protected = Mock(return_value={"data": "private-marker"})
        scope = "client" if action == "view_credit_ledger" else ACCOUNT_ID

        @probe.post("/protected")
        def guarded(request: Request):
            entry.require_account_permission(request, customer_account_id=scope, permission=action)
            return protected()

        with TestClient(probe) as client:
            response = client.post("/protected")
        protected.assert_not_called()

    assert response.status_code == 403, response.text
    assert set(response.json()) == {"detail"}
    for marker in ("Private appraiser", "Private sponsor", "hidden-cycle", "passed-and-closed",
                   "private-lot", "private-payment", "private-marker", "asc-975"):
        assert marker not in response.text
    assert business_state(store) == before
