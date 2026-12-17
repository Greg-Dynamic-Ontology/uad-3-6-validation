"""IT-80R2S1. Apply an eligible grant once.

Exercise the signup service directly with independent database connections.
Proposed result contract: CustomerSignup.grant_lot_id identifies the original
grant on both creation and replay. granted_credits remains the new increment.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from threading import Barrier
from types import SimpleNamespace

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as onboarding
from app.services.account_cycle_validation import CycleStore


def ledger(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
            for table in (
                "customer_signup_grants", "appraiser_license_grants",
                "cv_credit_lots", "cv_credit_history",
            )
        }


@pytest.mark.parametrize("concurrent", [False, True], ids=["duplicate", "concurrent"])
def test_it_80_r2_s1_apply_an_eligible_grant_once(tmp_path, monkeypatch, concurrent):
    path = tmp_path / "grant.sqlite3"
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    cycles = CycleStore()
    assert cycles.store.path == path.resolve()
    cycles.initialize()

    email = "casey@example.test"
    name = "Casey Morgan"
    number = "0008521"
    offer = {
        "version": "it80-r2-synthetic-v1",
        "grant_credits": 7,
        "eligibility": "verified_appraiser",
        "expiration": "never",
    }

    def submit(gate=None):
        store = CustomerValidationStore()
        assert store.path == path.resolve()

        def lookup(license_number, issuing_state):
            assert (license_number, issuing_state) == (number, "CO")
            if gate is not None:
                # Both requests reach the registry before either can commit.
                gate.wait(timeout=15)
            return {
                "license_number": number, "issuing_state": "CO",
                "status": "active", "name": name,
                "record_reference": "urn:asc:it80-r2-s1",
            }

        return onboarding.register_customer_without_offer(
            store,
            identity=onboarding.SignedInIdentity("user_it80_casey", email, True),
            onboarding_data=onboarding.InvitationOnboardingData(
                display_name=name, phone_number="12025550179", account_type="solo",
                account_information={
                    "display_name": "Morgan Appraisal",
                    "primary_contact_name": name,
                    "primary_contact_email": email,
                },
            ),
            now=datetime.now(timezone.utc),
            license_pair=(number, "CO"),
            registry=SimpleNamespace(lookup=lookup),
            offer=offer.copy(),
        )

    if concurrent:
        gate = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, gate) for _ in range(2)]
            results = [future.result(timeout=30) for future in futures]
    else:
        results = [submit(), submit()]

    account = results[0].customer_account_id
    user = results[0].user_account_id
    assert account and user
    original = ledger(path)
    assert all(len(rows) == 1 for rows in original.values()), {
        table: len(rows) for table, rows in original.items()
    }
    grant = original["customer_signup_grants"][0]
    license_grant = original["appraiser_license_grants"][0]
    lot = original["cv_credit_lots"][0]
    event = json.loads(original["cv_credit_history"][0]["document"])
    lot_id = lot["lot_id"]
    assert lot_id and lot_id == grant["lot_id"] == license_grant["lot_id"] == event["lot_id"]
    assert grant["customer_account_id"] == lot["account_id"] == event["customer_account_id"] == account
    assert grant["user_account_id"] == user
    assert event["kind"] == "introductory_credits_granted"
    assert event["onboarding_event"] == f"signup:{user}"
    assert event["offer_version"] == license_grant["offer_version"] == offer["version"]
    assert grant["granted_credits"] == lot["remaining"] == event["quantity"] == 7
    assert cycles.available_credits(account) == 7
    assert sorted(r.granted_credits for r in results) == [0, 7]

    # Replay after both initial requests have returned, using a fresh store.
    replay = submit()
    assert replay.granted_credits == 0
    assert ledger(path) == original
    assert CycleStore().available_credits(account) == 7
    for result in [*results, replay]:
        assert result.customer_account_id == account
        assert result.user_account_id == user
        assert result.verification_status == "verified"
        if result.granted_credits == 0:
            assert result.reason_code == "already_registered"
    for result in [replay, *results]:
        assert getattr(result, "grant_lot_id", None) == lot_id, (
            "IT-80R2S1: issuance and each retry must identify the same committed "
            "grant through CustomerSignup.grant_lot_id"
        )
