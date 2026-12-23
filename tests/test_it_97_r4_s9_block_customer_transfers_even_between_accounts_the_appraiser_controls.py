"""IT-97R4S9: Block customer transfers even between accounts the appraiser controls."""

import pytest

from app.services.account_cycle_validation import CreditRepository, CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


@pytest.mark.parametrize("kind", ["purchased", "complimentary"])
def test_block_customer_transfers_even_between_accounts_the_appraiser_controls(
    kind, billing_client, monkeypatch, tmp_path,
):
    from app.api import customer_validation_entry as entry

    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    cycles = CycleStore()
    assert cycles.store.path.parent == tmp_path.resolve()
    cycles.initialize()
    target = "second-account"
    lot = f"source-{kind}"
    with cycles.store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, 'Second account', 1)", (target,))
        # The billing fixture already grants billing administration on the source.
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'billing administrator', 1)",
                   (target, USER_ID))
        for account in (ACCOUNT_ID, target):
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'owner', 1)", (account, USER_ID))
            db.execute("INSERT INTO persona_assignments VALUES (?, 'appraiser', ?, 1)", (USER_ID, account))
        payment = "payment-97" if kind == "purchased" else f"signup:{USER_ID}"
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 7)", (lot, ACCOUNT_ID, payment))
        repo = CreditRepository(db)
        if kind == "purchased":
            repo.record(kind="purchased_credits_issued", customer_account_id=ACCOUNT_ID,
                        lot_id=lot, payment_id=payment, purchase_id="purchase-97",
                        merchant_environment="sandbox", catalog_version="test-97", quantity=7)
        else:
            repo.record(kind="introductory_credits_granted", source="signup",
                        customer_account_id=ACCOUNT_ID, lot_id=lot, onboarding_event=payment,
                        offer_version="offer-97", quantity=7, license_number="000979", issuing_state="CO")

    accounts = cycles.store.accounts_for_user(USER_ID)
    assert {a["customer_account_id"] for a in accounts
            if {"owner", "billing administrator"} <= set(a["roles"])} == {ACCOUNT_ID, target}

    def snapshot():
        balances = tuple(cycles.available_credits(account) for account in (ACCOUNT_ID, target))
        with cycles.store.connection() as db:
            lots = list(map(tuple, db.execute("SELECT * FROM cv_credit_lots ORDER BY lot_id")))
            ledger = list(map(tuple, db.execute("SELECT * FROM cv_credit_history ORDER BY event_id")))
        return balances, lots, ledger

    before = snapshot()
    assert before[0] == (7, 0)
    # Require an explicit policy denial, even for a valid, fully funded request.
    response = billing_client.post(
        "/credit-transfers",
        headers={"Origin": str(billing_client.base_url).rstrip("/"), "Sec-Fetch-Site": "same-origin",
                 "Idempotency-Key": f"transfer-97-{kind}"},
        json={"customer_account_id": ACCOUNT_ID, "destination_account_id": target,
              "lot_id": lot, "quantity": 3},
    )
    assert snapshot() == before
    assert response.status_code == 403, response.text
