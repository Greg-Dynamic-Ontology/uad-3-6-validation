"""IT-80R3S1. Display an account's current credit balance.

Proposed UI: visible balance and origin subtotals on the existing authorized
credit packages page. Proposed history kinds credit_lot_held, credit_lot_expired
and credit_lot_removed exclude the whole remaining lot. These fixtures describe
already decided states, without setting expiration or consumption policy.
"""
import re

import pytest
from playwright.sync_api import expect

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore, CreditRepository
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


OTHER = "it80-private-account"
PRIVATE_LABEL = "Private Appraisal 86421"


def issue(db, account, lot, quantity, origin):
    payment = f"payment-{lot}" if origin == "purchase" else f"signup:{USER_ID}"
    db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
               (lot, account, payment, quantity))
    common = dict(customer_account_id=account, lot_id=lot, quantity=quantity)
    history = CreditRepository(db)
    if origin == "purchase":
        history.record(kind="purchased_credits_issued", purchase_id=f"purchase-{lot}",
                       payment_id=payment, merchant_environment="sandbox",
                       catalog_version="synthetic-v1", **common)
    else:
        history.record(kind="introductory_credits_granted", source="signup",
                       offer_version="synthetic-offer-v1", invitation_id=None,
                       onboarding_event=payment, **common)


def snapshot(store):
    with store.connection() as db:
        return tuple(
            tuple(tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid"))
            for table in ("cv_credit_lots", "cv_credit_history")
        )


@pytest.fixture
def balances(billing_client, tmp_path):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    CycleStore(store).initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, ?)", (OTHER, PRIVATE_LABEL, 1))
        issue(db, OTHER, "private-lot", 86421, "purchase")
        issue(db, ACCOUNT_ID, "paid", 100, "purchase")
        issue(db, ACCOUNT_ID, "gift", 7, "grant")
        # The debit is already reflected in remaining. Never subtract it twice.
        assert db.execute(
            "UPDATE cv_credit_lots SET remaining=remaining-1 WHERE lot_id='paid'"
        ).rowcount == 1
        CreditRepository(db).record(
            event_type="validation_credit_consumed", customer_account_id=ACCOUNT_ID,
            actor_id=USER_ID, validation_credit_lot_id="paid", quantity=1,
        )
    assert CycleStore(store).available_credits(ACCOUNT_ID) == 106
    assert CycleStore(store).available_credits(OTHER) == 86421
    return store


def assert_private(response):
    for marker in (OTHER, PRIVATE_LABEL, "private-lot", "86421", "86,421"):
        assert marker not in response.text, "Another account's credit information was exposed"


@pytest.mark.parametrize("state", [None, "held", "expired", "removed"],
                         ids=["committed", "held", "expired", "removed"])
def test_it_80_r3_s1_display_current_credit_balance(billing_client, balances, page, state):
    if state:
        with balances.connection() as db:
            issue(db, ACCOUNT_ID, "unavailable", 100, "purchase")
            CreditRepository(db).record(
                kind=f"credit_lot_{state}", customer_account_id=ACCOUNT_ID,
                lot_id="unavailable", quantity=100,
            )
    before = snapshot(balances)
    response = billing_client.get("/credit-packages", params={"customer_account_id": ACCOUNT_ID})
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert_private(response)
    assert snapshot(balances) == before
    page.route("**/*", lambda route: route.abort())
    page.set_content(response.text)
    for field, value, label in (
        ("available-credit-balance", 106, r"available"),
        ("available-purchased-credits", 99, r"purchased"),
        ("available-complimentary-credits", 7, r"complimentary"),
    ):
        node = page.get_by_test_id(field)
        assert node.count() == 1, f"IT-80R3S1: expected one visible {field} on the account credit view"
        expect(node).to_be_visible()
        expect(node).to_have_text(str(value))
        assert re.search(label, node.locator("..").inner_text(), re.I), f"Missing label for {field}"


def test_it_80_r3_s1_deny_another_accounts_balance(billing_client, balances):
    before = snapshot(balances)
    response = billing_client.get("/credit-packages", params={"customer_account_id": OTHER})
    assert response.status_code in (403, 404)
    assert_private(response)
    assert snapshot(balances) == before
