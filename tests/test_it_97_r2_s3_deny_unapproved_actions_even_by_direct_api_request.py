"""IT-97R2S3: Reject direct requests before disclosing data or applying changes."""

from unittest.mock import Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


def business_state(store):
    with store.connection() as db:
        tables = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name != 'entry_audit' ORDER BY name"
        ).fetchall()
        return {name: [tuple(row) for row in db.execute(f'SELECT * FROM "{name}"')]
                for (name,) in tables}


@pytest.mark.parametrize("persona,action", [
    ("developer", "read_report"),
    ("qa_staff", "use_test_grant"),
    ("customer_support", "issue_refund"),
    ("billing_administrator", "adjust_credit_ledger"),
    ("financial_operator", "restore_validation_cycle"),
    ("validation_operator", "approve_refund"),
    ("auditor", "edit_audit_record"),
    ("appraiser", "verify_license"),
    ("appraisal_reviewer", "submit_appraisal"),
])
def test_deny_unapproved_actions_even_by_direct_api_request(
    billing_client, tmp_path, monkeypatch, persona, action,
):
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    store_identity = store.user_for_identity(IDENTITY_ID)
    assert store_identity["user_account_id"] == USER_ID
    with store.connection() as db:
        db.execute("INSERT INTO persona_assignments VALUES (?, ?, ?, 1)",
                   (USER_ID, persona, ACCOUNT_ID))
        if persona != "billing_administrator":
            db.execute("UPDATE entry_memberships SET role='reviewer' WHERE user_account_id=?",
                       (USER_ID,))
        if persona == "qa_staff":
            db.execute("INSERT INTO account_permission_grants VALUES (?, ?, 'test:use_test_grant', 1)",
                       (USER_ID, ACCOUNT_ID))

    # Simulate production only after the isolated test app has started.
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")
    protected = Mock(return_value={"secret": "private-result-marker"})
    before = business_state(store)
    params = {"customer_account_id": ACCOUNT_ID}
    if action == "read_report":
        response = billing_client.get("/validation-cycles/private-cycle", params=params)
    elif action == "submit_appraisal":
        response = billing_client.post("/validation-cycles", params=params, json={
            **params, "package_name": "report.xml", "xml_text": "<REPORT/>",
        })
    else:
        # No live admin operations. Exercise the server-side guard
        # before a protected handler, without adding routes to the UAD app.
        probe = FastAPI()

        @probe.post("/protected")
        def protected_action(request: Request):
            entry.require_account_permission(
                request, customer_account_id=ACCOUNT_ID, permission=action,
            )
            return protected()

        with TestClient(probe) as client:
            response = client.post("/protected")

    assert response.status_code == 403, response.text
    protected.assert_not_called()
    assert "private-result-marker" not in response.text
    assert business_state(store) == before


def test_environment_scoped_grant_is_checked_on_every_request(billing_client, monkeypatch, tmp_path):
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    with store.connection() as db:
        db.execute("INSERT INTO account_permission_grants VALUES (?, ?, 'test:issue_refund', 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO entry_accounts VALUES ('other', 'Other account', 1)")

    probe = FastAPI()

    @probe.post("/accounts/{account_id}/refund")
    def refund(request: Request, account_id: str):
        entry.require_account_permission(request, customer_account_id=account_id,
                                         permission="issue_refund")
        return {"allowed": True}

    url = f"/accounts/{ACCOUNT_ID}/refund"
    with TestClient(probe) as client:
        monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
        assert client.post(url).status_code == 200
        assert client.post("/accounts/other/refund").status_code == 403
        monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "production")
        assert client.post(url, headers={"X-Environment": "test"}).status_code == 403
        monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
        with store.connection() as db:
            db.execute("UPDATE account_permission_grants SET active=0 WHERE user_account_id=?",
                       (USER_ID,))
        assert client.post(url).status_code == 403
