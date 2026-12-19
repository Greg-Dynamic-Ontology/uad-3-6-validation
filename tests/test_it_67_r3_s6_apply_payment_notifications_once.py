"""IT-67R3S6: one issuance per payment, independent of notification identity.

Proposed successful-notification contract: HTTP 200, with the durable purchase
marked paid. Exactly one credit lot and one issuance history entry link that
payment and purchase to the accepted quantity and catalog version.
An older pending event is acknowledged without changing confirmed state.

Only identity and the provider verification boundary are substituted. Each
concurrent request uses its own TestClient/portal. A bounded barrier at the
verification boundary releases all initial captures together; no serial capture
primes the concurrent case. This exercises overlapping application requests,
not live provider cryptography or multiple server processes.
"""
from concurrent.futures import ThreadPoolExecutor
import json
from contextlib import closing
import sqlite3
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, billing_client


# IS-3R2S1: explicit merchant identity; nothing relies on a default merchant.
MERCHANT_ACCOUNT_ID = "it67-r3s6-merchant"


class NotificationProvider:
    merchant_environment = "sandbox"
    merchant_account_id = MERCHANT_ACCOUNT_ID

    def __init__(self):
        self.barrier = None

    allowed_checkout_origins = ("https://payments.example.test",)

    def create_checkout(self, **terms):
        return {
            "checkout_id": "checkout-r3s6",
            "checkout_url": "https://payments.example.test/checkout/r3s6",
            "merchant_environment": self.merchant_environment,
            "merchant_account_id": MERCHANT_ACCOUNT_ID,
        }

    def verify_notification(self, *, raw_body, signature):
        assert signature == "synthetic-verified-r3s6"
        event = json.loads(raw_body)
        if self.barrier is not None:
            self.barrier.wait(timeout=15)
        return event


def _notify(client, event):
    return client.post("/payment-notifications", content=json.dumps(event), headers={
        "Content-Type": "application/json",
        "Payment-Signature": "synthetic-verified-r3s6",
    })


def _snapshot():
    # A separate read-only connection observes committed state.
    with closing(sqlite3.connect(CustomerValidationStore().path.as_uri() + "?mode=ro", uri=True)) as db:
        return {
            name: db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
            for name in ("credit_purchases", "credit_purchase_quotes",
                         "cv_credit_lots", "cv_credit_history")
        }


def _assert_issued_once(client, purchase_id, quote, before):
    state = _snapshot()
    prior_lots = before["cv_credit_lots"]
    new_lots = [row for row in state["cv_credit_lots"] if row not in prior_lots]
    assert all(row in state["cv_credit_lots"] for row in prior_lots)
    assert len(new_lots) == 1, "One captured payment must create exactly one credit lot."
    _, account_id, payment_id, remaining = new_lots[0]
    assert (account_id, payment_id, remaining) == (
        ACCOUNT_ID, "payment-r3s6", quote["quantity"],
    )
    assert CycleStore().available_credits(ACCOUNT_ID) == 7 + quote["quantity"]
    history = [row for row in state["cv_credit_history"]
               if row not in before["cv_credit_history"]]
    assert len(history) == 1, "Duplicate notifications must not duplicate issuance history."
    record = json.loads(history[0][1])
    assert record["purchase_id"] == purchase_id
    assert record["payment_id"] == "payment-r3s6"
    assert record["quantity"] == quote["quantity"]
    assert record["catalog_version"] == quote["catalog_version"]
    purchase = client.get(f"/credit-purchases/{purchase_id}",
                          params={"customer_account_id": ACCOUNT_ID})
    assert purchase.status_code == 200
    assert purchase.json()["status"] == "paid"
    assert purchase.json()["accepted_quote"] == quote
    assert state["credit_purchase_quotes"] == before["credit_purchase_quotes"]
    return state


@pytest.mark.parametrize("delivery", ["repeated", "concurrent", "older-pending"])
def test_it_67_r3_s6_apply_payment_notifications_once(
    billing_client, monkeypatch, delivery,
):
    from app import main
    from app.api import customer_validation_entry as entry

    provider = NotificationProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    CycleStore().initialize()
    with CustomerValidationStore().connection() as db:
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, ?)",
                   ("prior-r3s6", ACCOUNT_ID, "prior-payment", 7))
    selected = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert selected.status_code == 201, "SETUP: create the quote."
    accepted = billing_client.post(
        f"/credit-quotes/{selected.json()['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200, "SETUP: accept the quote."
    quote = accepted.json()
    started = billing_client.post("/credit-checkouts",
        headers={"Idempotency-Key": "r3s6-purchase"},
        json={"customer_account_id": ACCOUNT_ID, "quote_id": quote["quote_id"]})
    assert started.status_code == 201, "SETUP: start one checkout."
    checkout = started.json()
    before = _snapshot()
    event = {
        "event_id": "capture-r3s6-0",
        "payment_id": "payment-r3s6",
        "status": "captured",
        "purchase_id": checkout["purchase_id"],
        "customer_account_id": ACCOUNT_ID,
        "checkout_id": checkout["checkout_id"],
        "amount_cents": quote["price_cents"],
        "currency": quote["currency"],
        "merchant_environment": "sandbox",
        "merchant_account_id": MERCHANT_ACCOUNT_ID,
        "occurred_at": "2026-01-02T12:00:00+00:00",
    }
    events = [dict(event, event_id=f"capture-r3s6-{i}") for i in range(4)]

    if delivery == "concurrent":
        provider.barrier = Barrier(len(events))

        def send(item):
            with TestClient(main.app, follow_redirects=False) as client:
                return _notify(client, item)

        with ThreadPoolExecutor(max_workers=len(events)) as pool:
            responses = list(pool.map(send, events))
        provider.barrier = None
    elif delivery == "repeated":
        # Includes an exact replay as well as distinct notification identities.
        responses = [_notify(billing_client, item) for item in events + [events[0]]]
    else:
        responses = [_notify(billing_client, events[0])]

    assert all(response.status_code == 200 for response in responses), (
        "IT-67R3S6: acknowledge verified captures and retries after one durable "
        f"issuance; got HTTP {[response.status_code for response in responses]}."
    )
    confirmed = _assert_issued_once(
        billing_client, checkout["purchase_id"], quote, before,
    )

    if delivery == "older-pending":
        pending = dict(event, event_id="older-pending-r3s6", status="pending",
                       occurred_at="2026-01-02T11:00:00+00:00")
        response = _notify(billing_client, pending)
        assert response.status_code == 200, "Acknowledge an obsolete pending notification."
        assert _snapshot() == confirmed, (
            "An older pending notification must not undo capture, alter the "
            "accepted quote, or change credit lots or issuance history."
        )