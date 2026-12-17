"""IT-80R3S3. Apply configured complimentary-credit expiration.

Proposed terms: expiration is "never" or an ISO 8601 UTC instant, exclusive.
Persist the deadline as expires_at on the original grant history event.
The clock and quantities are fixtures, not commercial defaults.
"""
from datetime import datetime, timedelta, timezone
import json
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import account_cycle_validation as cycles
from app.services import customer_invitations as onboarding
from app.services.customer_accounts import CustomerAccountRole


@pytest.mark.parametrize("offset", [0, 1, None], ids=["at-cutoff", "after-cutoff", "never"])
def test_it_80_r3_s3_apply_configured_complimentary_credit_expiration(
    tmp_path, monkeypatch, page, offset
):
    path = tmp_path / "expiry.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(main.app.state, "configuration_file", cycles.ROOT / "config/configuration.ttl")
    monkeypatch.setattr(main.app.state, "introductory_offer", None, raising=False)
    monkeypatch.setattr(main.app.state, "_introductory_offer_versions", {}, raising=False)
    store = CustomerValidationStore()
    assert store.path == path.resolve()
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    cutoff = datetime(2031, 4, 15, 12, tzinfo=timezone.utc)
    clock = cutoff - timedelta(days=2)
    monkeypatch.setattr(cycles, "now", lambda: clock)
    provider = Mock()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    terms = {
        "version": "test-never" if offset is None else "test-expiring",
        "grant_credits": 7,
        "eligibility": "verified_appraiser",
        "expiration": "never" if offset is None else cutoff.isoformat(),
    }
    try:
        main.configure_introductory_offer(main.app, terms.copy())
    except onboarding.InvalidIntroductoryOffer:
        pytest.fail(f"IT-80R3S3: approved expiration {terms['expiration']} was rejected")

    identity = onboarding.SignedInIdentity("it80-expiry", "casey@example.test", True)
    name = "Casey Morgan"

    def lookup(license_number, issuing_state):
        return dict(license_number=license_number, issuing_state=issuing_state,
                    name=name, status="active", record_reference="urn:asc:it80-expiry")

    signup = onboarding.register_customer_without_offer(
        store, identity=identity, now=clock, license_pair=("0008033", "CO"),
        registry=SimpleNamespace(lookup=lookup), offer=main.app.state.introductory_offer,
        onboarding_data=onboarding.InvitationOnboardingData(
            display_name=name, phone_number="12025550179", account_type="solo",
            account_information={"display_name": "Morgan Appraisal",
                                 "primary_contact_name": name,
                                 "primary_contact_email": identity.email},
        ),
    )
    assert signup.granted_credits == 7 and signup.grant_lot_id
    account, user = signup.customer_account_id, signup.user_account_id
    # Supply verified phone and independent permissions only in the disposable store.
    with store.connection() as db:
        db.execute("UPDATE entry_users SET phone_verified=1 WHERE user_account_id=?", (user,))
        for role in (CustomerAccountRole.BILLING_ADMINISTRATOR, CustomerAccountRole.VALIDATOR):
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                       (account, user, role.value))
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {"id": identity.identity_id})

    def history():
        with store.connection() as db:
            return [json.loads(r[0]) for r in db.execute(
                "SELECT document FROM cv_credit_history ORDER BY event_id"
            )]

    grant, = history()
    assert grant["kind"] == "introductory_credits_granted"
    assert grant["lot_id"] == signup.grant_lot_id and grant["quantity"] == 7
    assert grant["offer_version"] == terms["version"]
    clock = cutoff - timedelta(microseconds=1)
    assert ledger.available_credits(account) == 7
    # Changing the current offer cannot extend the original lot.
    if offset is not None:
        main.configure_introductory_offer(
            main.app, dict(terms, version="replacement-never", expiration="never")
        )
    page.route("**/*", lambda route: route.abort())
    client = TestClient(main.app, follow_redirects=False)
    params = {"customer_account_id": account}

    def view(quantity):
        response = client.get("/credit-packages", params=params)
        assert response.status_code == 200
        page.set_content(response.text)
        for field in ("available-credit-balance", "available-complimentary-credits"):
            node = page.get_by_test_id(field)
            expect(node).to_be_visible()
            expect(node).to_have_text(str(quantity))
        return " ".join(page.locator("body").inner_text().split())

    try:
        view(7)
        clock = cutoff + timedelta(seconds=1 if offset is None else offset)
        if offset is None:
            assert ledger.available_credits(account) == 7
            view(7)
            assert history() == [grant]
        else:
            report = cycles.ROOT / "tests/fixtures/it_46/r1/s1/SF1_Appraisal_v1.4.xml"
            response = client.post(
                "/validation-cycles", params=params,
                headers={"Idempotency-Key": "it80-expired-credit"},
                json=dict(**params, package_name=report.name,
                          xml_text=report.read_text(encoding="utf-8-sig")),
            )
            assert response.status_code == 402, (
                f"Expired credits must not fund a new validation, got HTTP {response.status_code}"
            )
            assert cycles.CycleStore().available_credits(account) == 0
            visible = view(0)
            assert re.search(r"\bexpired\b", visible, re.I), visible
            assert re.search(r"\b7\b", visible), "Show the expired quantity"
            assert datetime.fromisoformat(grant["expires_at"]) == cutoff
            events = history()
            assert events[0] == grant
            assert all(e.get("kind") == "credit_lot_expired" and
                       e["lot_id"] == signup.grant_lot_id and e["quantity"] == 7
                       for e in events[1:])
            assert len(events) <= 2
            with store.connection() as db:
                assert not db.execute("SELECT 1 FROM cv_validation_entitlements").fetchone()
                assert not db.execute("SELECT 1 FROM cv_cycles").fetchone()
    finally:
        client.close()

    assert not provider.mock_calls, "Expiration must not contact the payment provider"
    with store.connection() as db:
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if "refund" in table.lower():
                quoted = '"' + table.replace('"', '""') + '"'
                assert not db.execute(f"SELECT 1 FROM {quoted}").fetchone()
