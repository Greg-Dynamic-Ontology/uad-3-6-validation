"""IT-80R3S4. Present a configured low-credit warning.

Proposed contract: app.state.low_credit_threshold is an approved nonnegative
integer. Warn at or below it on the selected account's /validation/ page.
The warning's purchase link opens the existing account-scoped catalog.
Thresholds here are synthetic and do not establish a commercial default.
"""
import re
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CreditRepository, CycleStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, USER_ID, billing_client,
)


def financial_state(store):
    with store.connection() as db:
        tables = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )]
        state = {}
        for table in tables:
            if table.startswith(("cv_credit_", "credit_", "payment_")):
                quoted = '"' + table.replace('"', '""') + '"'
                state[table] = tuple(tuple(row) for row in db.execute(f"SELECT * FROM {quoted}"))
        return state


@pytest.mark.parametrize("threshold,available,billing,warning_expected", [
    pytest.param(3, 0, True, True, id="empty"),
    pytest.param(5, 3, True, True, id="below"),
    pytest.param(3, 3, True, True, id="at-threshold"),
    pytest.param(2, 3, True, False, id="above"),
    pytest.param(3, 3, False, True, id="validator-without-billing"),
])
def test_it_80_r3_s4_present_configured_low_credit_warning(
    billing_client, tmp_path, monkeypatch, page, threshold, available, billing,
    warning_expected,
):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    ledger = CycleStore(store)
    ledger.initialize()
    monkeypatch.setattr(main.app.state, "low_credit_threshold", threshold, raising=False)
    provider = Mock()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    with store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.VALIDATOR.value))
        if not billing:
            assert db.execute(
                "UPDATE entry_memberships SET active=0 WHERE customer_account_id=? "
                "AND user_account_id=? AND role=?",
                (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value),
            ).rowcount == 1
        # Held credits must not suppress a warning about spendable credits.
        history = CreditRepository(db)
        for lot, quantity in (("spendable", available), ("held", 100)):
            if quantity == 0:
                continue
            payment = f"payment-{lot}"
            db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                       (lot, ACCOUNT_ID, payment, quantity))
            history.record(kind="purchased_credits_issued", customer_account_id=ACCOUNT_ID,
                           lot_id=lot, quantity=quantity, payment_id=payment,
                           purchase_id=f"purchase-{lot}", merchant_environment="sandbox",
                           catalog_version="synthetic-v1")
            if lot == "held":
                history.record(kind="credit_lot_held", customer_account_id=ACCOUNT_ID,
                               lot_id=lot, quantity=quantity)

    assert ledger.available_credits(ACCOUNT_ID) == available
    before = financial_state(store)
    params = {"customer_account_id": ACCOUNT_ID}
    response = billing_client.get("/validation/", params=params)
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    # Render the real response with no access to external services.
    unexpected = []

    def render(route):
        request = route.request
        if request.url == str(response.request.url) and request.method == "GET":
            route.fulfill(status=200, content_type="text/html", body=response.text)
        else:
            if request.method != "GET" or request.resource_type in ("xhr", "fetch", "document"):
                unexpected.append((request.method, urlsplit(request.url).path))
            route.abort()

    page.route("**/*", render)
    page.goto(str(response.request.url))
    assert not unexpected, "Opening the account page triggered an unexpected request"
    assert not provider.mock_calls
    assert financial_state(store) == before
    warning = page.get_by_test_id("low-credit-warning")
    if warning_expected:
        assert warning.count() == 1, (
            f"IT-80R3S4: expected a low-credit warning for {available} available "
            f"credits at configured threshold {threshold}"
        )
        expect(warning).to_be_visible()
        text = " ".join(warning.inner_text().split())
        assert re.search(r"\bcredits?\b", text, re.I)
        assert re.search(r"\b(low|running out|none|no|depleted|exhausted)\b", text, re.I)
    else:
        expect(warning).to_be_hidden()

    if billing and warning_expected:
        link = warning.get_by_role("link", name=re.compile(r"buy|purchase|add|packages", re.I))
        expect(link).to_be_visible()
        target = urlsplit(link.evaluate("node => node.href"))
        assert (target.scheme, target.netloc) == ("http", "testserver")
        assert target.path == "/credit-packages"
        assert parse_qs(target.query, keep_blank_values=True) == {"customer_account_id": [ACCOUNT_ID]}
        catalog = billing_client.get(target.path + "?" + target.query)
        assert catalog.status_code == 200
        assert 'data-testid="credit-package-catalog"' in catalog.text
    elif not billing:
        assert warning.locator("a[href*='credit-packages']").count() == 0
        assert billing_client.get("/credit-packages", params=params).status_code == 403

    assert not provider.mock_calls
    assert financial_state(store) == before
    assert ledger.available_credits(ACCOUNT_ID) == available
