"""IT-98R7S4. Explicit approval reopens live checkout for new requests only."""
import json
import socket
from datetime import datetime, timezone

import pytest

from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import IDENTITY_ID
from tests.test_it_98_r4_s1_match_the_live_catalog_to_the_server import (
    ACCOUNT_ID, PRICE_IDS, billing_client, sandbox,
)


def test_resume_after_authorized_review(sandbox, billing_client, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external connection during simulated resumption")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    sessions, _ = sandbox
    provider = billing_client.app.state._configured_checkout
    merchant = provider.merchant_account_id
    assert provider.merchant_environment == "production"
    ledger = CycleStore()
    ledger.initialize()
    identity = {"id": IDENTITY_ID, "email_verified": True}
    monkeypatch.setattr(entry, "_verified_identity", lambda request: dict(identity))
    with ledger.store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES ('operator98', 'identity98', 'Ops', '12025550124', 1)")
        db.execute("INSERT INTO entry_accounts VALUES ('ops98', 'Internal operations', 1)")
        db.execute("INSERT INTO persona_assignments VALUES ('operator98', 'financial_operator', 'ops98', 1)")
        db.execute("INSERT INTO account_permission_grants VALUES ('operator98', 'ops98', ?, 1)",
                   (f"production:merchant:{merchant}:suspend_live_sales",))
        db.execute("INSERT INTO account_permission_grants VALUES ('operator98', 'ops98', ?, 1)",
                   (f"production:merchant:{merchant}:resume_live_sales",))

    account = {"customer_account_id": ACCOUNT_ID}
    headers = {"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"}

    def accept_quote():
        selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
        assert selected.status_code == 201
        quote = selected.json()["quote_id"]
        assert billing_client.post(f"/credit-quotes/{quote}/accept", json=account).is_success
        return quote

    def checkout(quote, key):
        return billing_client.post("/credit-checkouts", json={**account, "quote_id": quote},
                                   headers={**headers, "Idempotency-Key": key})

    original = accept_quote()
    identity["id"] = "identity98"
    suspended = billing_client.post("/live-sales/suspend", headers=headers, json={"reason": "Review sales"})
    assert suspended.is_success and suspended.json()["status"] == "suspended"
    identity["id"] = IDENTITY_ID
    blocked = checkout(original, "rejected-98")
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "live_sales_suspended"
    assert not sessions

    identity["id"] = "identity98"
    reason = "Merchant and checkout configuration reviewed and approved"
    start = datetime.now(timezone.utc)
    resumed = billing_client.post("/live-sales/resume", headers=headers,
                                  json={"reason": reason, "approved": True})
    end = datetime.now(timezone.utc)
    assert resumed.is_success, f"Explicitly approved resumption returned HTTP {resumed.status_code}"
    assert resumed.json()["status"] == "active"
    assert not sessions
    with ledger.store.connection() as db:
        suspended_event, approval = [json.loads(row[0]) for row in db.execute(
            "SELECT document FROM live_sales_audit ORDER BY transition_id"
        )]
        assert suspended_event["new_state"] == "suspended"
        assert dict(merchant_environment="production", merchant_account_id=merchant,
                    actor_id="operator98", reason=reason, action="resume",
                    previous_state="suspended", new_state="active").items() <= approval.items()
        assert start <= datetime.fromisoformat(approval["recorded_at"]) <= end
        assert db.execute("SELECT COUNT(*) FROM credit_purchases").fetchone()[0] == 0

    identity["id"] = IDENTITY_ID
    retry = checkout(original, "rejected-98")
    assert retry.status_code == 409 and "checkout_url" not in retry.json()
    assert not sessions
    fresh = accept_quote()
    assert fresh != original
    created = checkout(fresh, "fresh-98")
    assert created.status_code == 201 and created.json()["checkout_url"]
    (form, purchase, seen), = sessions
    assert form["client_reference_id"] == [created.json()["purchase_id"]]
    assert purchase["accepted_quote"]["quote_id"] == fresh
    assert set(PRICE_IDS.values()) <= seen
    with ledger.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM credit_purchases").fetchone()[0] == 1
