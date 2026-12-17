"""IT-80R4S1. Trace balance changes to their originating events.

Proposed account UI on /credit-packages: credit-history contains credit-history-entry
rows with visible history-id, history-kind, history-quantity and history-origin
fields. IDs use the durable ledger event_id. Quantities are signed changes.
The proposed credit_adjustment event links a correction to its original row.
Seed already committed evidence only. This test grants no adjustment authority.
"""
import re

import pytest
from playwright.sync_api import expect

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CreditRepository, CycleStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


OTHER = "private-account-it80"
PRIVATE = "private-purchase-it80"


def snapshot(store):
    with store.connection() as db:
        return (
            [tuple(r) for r in db.execute(
                "SELECT event_id, document FROM cv_credit_history ORDER BY event_id")],
            [tuple(r) for r in db.execute(
                "SELECT * FROM cv_credit_lots ORDER BY lot_id")],
        )


def record(db, **fields):
    CreditRepository(db).record(**fields)
    return str(db.execute("SELECT last_insert_rowid()").fetchone()[0])


@pytest.fixture
def history_store(billing_client, tmp_path):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    CycleStore(store).initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)", (OTHER, "Private customer"))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("private-lot", OTHER, "private-payment", 500))
        record(db, customer_account_id=OTHER, kind="purchased_credits_issued",
               lot_id="private-lot", purchase_id=PRIVATE, quantity=500,
               payment_id="private-payment", merchant_environment="sandbox",
               catalog_version="test-v1")
        onboarding = f"signup:{USER_ID}"
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("grant-lot", ACCOUNT_ID, onboarding, 7))
        grant = record(db, customer_account_id=ACCOUNT_ID, kind="introductory_credits_granted",
                       lot_id="grant-lot", source="signup", invitation_id=None,
                       onboarding_event=onboarding, offer_version="test-offer-v1", quantity=7)
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("paid-lot", ACCOUNT_ID, "payment-8041", 100))
        purchase = record(db, customer_account_id=ACCOUNT_ID, kind="purchased_credits_issued",
                          purchase_id="purchase-8041", payment_id="payment-8041",
                          merchant_environment="sandbox", catalog_version="test-v1",
                          lot_id="paid-lot", quantity=100)
        expected = {
            grant: ("grant", 7, onboarding),
            purchase: ("purchase", 100, "purchase-8041"),
        }
        # Two uses of one lot must remain individually traceable.
        for cycle in ("cycle-A", "cycle-B"):
            assert db.execute(
                "UPDATE cv_credit_lots SET remaining=remaining-1 WHERE lot_id='paid-lot'"
            ).rowcount == 1
            debit = record(db, customer_account_id=ACCOUNT_ID, actor_id=USER_ID,
                           event_type="validation_credit_consumed", quantity=1,
                           validation_credit_lot_id="paid-lot", validation_cycle_id=cycle)
            expected[debit] = ("consumption", -1, cycle)
    return store, expected, debit


def test_it_80_r4_s1_trace_balance_changes_to_originating_events(
    billing_client, history_store, page
):
    store, expected, original_debit = history_store
    page.route("**/*", lambda route: route.abort())

    def review():
        before = snapshot(store)
        response = billing_client.get("/credit-packages", params={"customer_account_id": ACCOUNT_ID})
        assert response.status_code == 200
        assert snapshot(store) == before, "Viewing history must not change financial evidence"
        assert PRIVATE not in response.text and OTHER not in response.text
        page.set_content(response.text)
        section = page.get_by_test_id("credit-history")
        assert section.count() == 1, "IT-80R4S1: missing account credit history"
        expect(section).to_be_visible()
        rows = section.get_by_test_id("credit-history-entry")
        assert rows.count() == len(expected)
        actual = {}
        for row in rows.all():
            expect(row).to_be_visible()

            def field(name):
                node = row.get_by_test_id("history-" + name)
                expect(node).to_be_visible()
                return node.inner_text().strip()

            key = field("id")
            assert key and key not in actual
            quantity = field("quantity").replace("−", "-")
            assert re.fullmatch(r"[+-]?[0-9]+", quantity)
            actual[key] = (field("kind").casefold(), int(quantity), field("origin"))
            if actual[key][0] == "adjustment":
                assert field("corrects") == original_debit
        assert actual == expected
        total = sum(item[1] for item in actual.values())
        assert total == CycleStore(store).available_credits(ACCOUNT_ID)
        balance = page.get_by_test_id("available-credit-balance")
        expect(balance).to_be_visible()
        expect(balance).to_have_text(str(total))
        return actual

    assert CycleStore(store).available_credits(ACCOUNT_ID) == 105
    original = review()
    evidence, _ = snapshot(store)
    # A separately approved compensating credit restores the second debit.
    with store.connection() as db:
        assert db.execute(
            "UPDATE cv_credit_lots SET remaining=remaining+1 WHERE lot_id='paid-lot'"
        ).rowcount == 1
        correction = record(
            db, kind="credit_adjustment", customer_account_id=ACCOUNT_ID,
            lot_id="paid-lot", quantity=1, adjustment_id="correction-8041",
            corrects_event_id=int(original_debit), actor_id="synthetic-auditor",
            reason="Restore the undelivered validation",
        )
    expected[correction] = ("adjustment", 1, "correction-8041")
    assert CycleStore(store).available_credits(ACCOUNT_ID) == 106
    updated = review()
    assert {key: updated[key] for key in original} == original
    assert review() == updated
    after, _ = snapshot(store)
    assert after[:-1] == evidence and str(after[-1][0]) == correction


def test_it_80_r4_s1_protect_credit_history(billing_client, history_store):
    store, _, _ = history_store
    before = snapshot(store)
    foreign = billing_client.get("/credit-packages", params={"customer_account_id": OTHER})
    assert foreign.status_code in (403, 404)
    assert PRIVATE not in foreign.text
    with store.connection() as db:
        assert db.execute(
            "UPDATE entry_memberships SET active=0 WHERE customer_account_id=? "
            "AND user_account_id=? AND role=?",
            (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value),
        ).rowcount == 1
    denied = billing_client.get("/credit-packages", params={"customer_account_id": ACCOUNT_ID})
    assert denied.status_code in (403, 404)
    for marker in ("purchase-8041", "cycle-A", "cycle-B", "credit-history-entry"):
        assert marker not in denied.text
    assert snapshot(store) == before
