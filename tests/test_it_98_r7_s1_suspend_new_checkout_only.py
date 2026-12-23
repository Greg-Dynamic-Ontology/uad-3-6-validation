"""IT-98R7S1. Proposed operator endpoint and durable audit for production checkout."""
import json
import socket
from datetime import datetime, timezone

import pytest

from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore, ROOT
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import _credits
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import IDENTITY_ID, USER_ID
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import ACCOUNT_ID, billing_client, sandbox


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
def test_suspend_new_checkout_only(sandbox, billing_client, monkeypatch, tmp_path):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected connection during offline sales suspension")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, merchant, _, calls = sandbox
    ledger = CycleStore()
    ledger.initialize()
    identity = {"id": IDENTITY_ID, "email_verified": True}
    monkeypatch.setattr(entry, "_verified_identity", lambda request: dict(identity))
    monkeypatch.setattr(billing_client.app.state, "configuration_file", ROOT / "config/configuration.ttl")
    assert ledger.store.path.parent == tmp_path.resolve()
    with ledger.store.connection() as db:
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
        db.execute("INSERT INTO entry_users VALUES ('operator98', 'identity98', 'Ops', '12025550124', 1)")
        db.execute("INSERT INTO entry_accounts VALUES ('ops98', 'Internal operations', 1)")
        db.execute("INSERT INTO persona_assignments VALUES ('operator98', 'financial_operator', 'ops98', 1)")
        db.execute("INSERT INTO account_permission_grants VALUES ('operator98', 'ops98', ?, 1)",
                   (f"production:merchant:{merchant}:suspend_live_sales",))
        entry._initialize_purchases(db)
        entry._initialize_payment_issuances(db)
        scope = dict(merchant_environment=mode, merchant_account_id=merchant)
        purchase = dict(**scope, purchase_id="prior98", customer_account_id=ACCOUNT_ID,
                        checkout_id="cs_live_Prior98", status="pending",
                        accepted_quote=dict(quantity=100, price_cents=50000, currency="USD",
                                            catalog_version="synthetic"))
        db.execute("INSERT INTO credit_purchases VALUES (?, ?, ?)",
                   ("prior98", ACCOUNT_ID, json.dumps(purchase)))
        entry._issue_captured_payment(db, purchase, dict(
            **scope, payment_id="pi_Prior98", event_id="evt_Prior98",
            amount_cents=50000, currency="USD", status="captured",
        ))

    account = {"customer_account_id": ACCOUNT_ID}
    headers = {"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin"}
    quotes = {}
    for channel in ("browser", "api"):
        selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
        assert selected.status_code == 201
        quotes[channel] = selected.json()["quote_id"]
        assert billing_client.post(f"/credit-quotes/{quotes[channel]}/accept", json=account).is_success
    assert ledger.available_credits(ACCOUNT_ID) == 100
    credits = _credits()
    prior_calls = list(calls)
    identity["id"] = "identity98"
    reason = "Investigate settlement discrepancy"
    start = datetime.now(timezone.utc)
    suspended = billing_client.post("/live-sales/suspend", headers=headers, json={"reason": reason})
    assert suspended.is_success, f"Authorized suspension returned HTTP {suspended.status_code}"
    end = datetime.now(timezone.utc)
    identity["id"] = IDENTITY_ID
    for channel, quote_id in quotes.items():
        response = billing_client.post(
            "/credit-checkouts", json={**account, "quote_id": quote_id},
            headers={**(headers if channel == "browser" else {}), "Idempotency-Key": f"blocked-{channel}"},
        )
        assert response.status_code in (409, 503), (channel, response.status_code)
        assert "suspend" in response.text.lower() and "checkout_url" not in response.json()
    assert calls == prior_calls
    assert _credits() == credits
    with ledger.store.connection() as db:
        (document,), = db.execute("SELECT document FROM live_sales_audit").fetchall()
        audit = json.loads(document)
        assert dict(**scope, actor_id="operator98", reason=reason, previous_state="active",
                    new_state="suspended").items() <= audit.items()
        assert start <= datetime.fromisoformat(audit["recorded_at"]) <= end
        assert db.execute("SELECT COUNT(*) FROM credit_purchases").fetchone()[0] == 1

    report = ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
    started = billing_client.post(
        "/validation-cycles", params=account, headers={**headers, "Idempotency-Key": "prior-credit"},
        json={**account, "package_name": report.name, "xml_text": report.read_text(encoding="utf-8-sig")},
    )
    assert started.status_code == 201
    assert ledger.available_credits(ACCOUNT_ID) == 99
    assert _credits()[0] == [(credits[0][0][0], ACCOUNT_ID, "pi_Prior98", 99)]
