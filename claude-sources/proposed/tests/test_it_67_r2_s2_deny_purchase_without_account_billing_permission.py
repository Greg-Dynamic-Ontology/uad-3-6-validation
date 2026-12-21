"""IT-67R2S2: deny checkout without active account billing permission.

Real HTTP routing, authorization and temporary SQLite persistence are used.
Only the external verified identity and provider are substitutes. The same
POST endpoint serves browser/API callers; this is HTTP coverage, not browser
rendering coverage. No real payment or development credits are required.
"""

import sqlite3

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r2s2-merchant"


def _snapshot():
    path = CustomerValidationStore().path
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        return tuple(db.iterdump())


class RecordingProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID
    def __init__(self):
        self.calls = []

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        self.calls.append(terms)
        return {"checkout_id": "unexpected-checkout",
                "checkout_url": "https://payments.example.test/unexpected",
                "merchant_environment": self.merchant_environment,
                "merchant_account_id": self.merchant_account_id}


@pytest.mark.parametrize("case", [
    "anonymous", "validator_only", "inactive_membership", "no_membership",
    "billing_in_other_account", "inactive_account",
])
@pytest.mark.parametrize("spoof_actor", [False, True], ids=["verified-identity", "forged-actor"])
def test_it_67_r2_s2_deny_purchase_without_account_billing_permission(
    billing_client, monkeypatch, case, spoof_actor,
):
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    CycleStore().initialize()
    provider = RecordingProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)

    # A real authorized user first records and accepts a valid quote. Thus a
    # later denial cannot be explained by missing, expired or unaccepted terms.
    created = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-500",
    })
    assert created.status_code == 201, "SETUP: valid quote creation must work."
    quote_id = created.json()["quote_id"]
    accepted = billing_client.post(f"/credit-quotes/{quote_id}/accept", json={
        "customer_account_id": ACCOUNT_ID,
    })
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"
    assert provider.calls == []

    other_user = "it67-r2-s2-user"
    other_identity = "it67-r2-s2-identity"
    with store.connection() as db:
        db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, ?)",
                   (other_user, other_identity, "Other User", "12025550124", 1))
        if case in {"validator_only", "inactive_membership", "inactive_account"}:
            role = "validator" if case == "validator_only" else "billing administrator"
            active = 0 if case == "inactive_membership" else 1
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                       (ACCOUNT_ID, other_user, role, active))
        if case == "billing_in_other_account":
            db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)",
                       ("other-account", "Other Account", 1))
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, ?)",
                       ("other-account", other_user, "billing administrator", 1))
        if case == "inactive_account":
            db.execute("UPDATE entry_accounts SET active=0 WHERE customer_account_id=?",
                       (ACCOUNT_ID,))

    monkeypatch.setattr(entry, "_verified_identity", lambda request:
                        None if case == "anonymous" else {"id": other_identity})
    payload = {"customer_account_id": ACCOUNT_ID, "quote_id": quote_id}
    if spoof_actor:
        # This identity really has billing permission; the caller does not.
        payload["actor_id"] = USER_ID
    before = _snapshot()
    response = billing_client.post("/credit-checkouts", json=payload)
    if spoof_actor:
        assert response.status_code in {401, 403, 422}, (
            "Client-supplied actor identity must not authorize checkout."
        )
        if response.status_code == 422:
            assert "actor_id" in response.text
    else:
        expected = 401 if case == "anonymous" else 403
        assert response.status_code == expected, (
            f"IT-67R2S2: {case} must be denied with HTTP {expected}; "
            f"got HTTP {response.status_code}."
        )
    assert "location" not in response.headers
    assert provider.calls == [], "Denied requests must never contact the checkout provider."
    assert _snapshot() == before, (
        "Denied requests must not create or change a purchase obligation, "
        "checkout, quote, credit lot or credit-history entry."
    )
