"""IT-99R4S1. Route checkout and browser returns locally with IT-98's mock Stripe."""
import socket

import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from app.railway_routing import create_router
from app.services.account_cycle_validation import CycleStore
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, _read_purchase, billing_client, sandbox as stripe_fixture,
)


ORIGIN = "https://dynamicontology.com"


@pytest.fixture
def sandbox(stripe_fixture, monkeypatch):
    mode, merchant, destination, calls = stripe_fixture
    base = "/uad" if mode == "production" else "/uad-qa"
    page = f"{ORIGIN}{base}/credit-packages?customer_account_id={ACCOUNT_ID}"
    returns = {"success_url": page + "&checkout=success", "cancel_url": page + "&checkout=cancel"}
    for field, url in returns.items():
        monkeypatch.setenv("UAD_PAYMENT_" + field.upper(), url)
    return mode, merchant, destination, calls, base, returns


def test_generate_checkout_destinations_from_trusted_configuration(sandbox, billing_client, monkeypatch):
    # Windows asyncio uses loopback sockets to initialize the ASGI event loop.
    def guard(original):
        def local_only(sock, address):
            if address[0] not in ("127.0.0.1", "::1"):
                pytest.fail("Unexpected external checkout connection")
            return original(sock, address)
        return local_only

    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex))
    mode, merchant, destination, calls, base, returns = sandbox
    other = PlainTextResponse("Wrong deployment", status_code=421)
    gateway = create_router(production=billing_client.app if base == "/uad" else other,
                            qa=billing_client.app if base == "/uad-qa" else other, website=other)
    browser = TestClient(gateway, base_url=ORIGIN, follow_redirects=False)
    browser.headers.update({"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"})
    browser.app_state.update(billing_client.app_state)
    cycles = CycleStore()
    cycles.initialize()

    def ledger():
        with cycles.store.connection() as db:
            return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                         for table in ("cv_credit_lots", "cv_credit_history"))

    assert ledger() == (0, 0)
    account = {"customer_account_id": ACCOUNT_ID}
    selected = browser.post(base + "/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201, selected.text
    quote_id = selected.json()["quote_id"]
    accepted = browser.post(f"{base}/credit-quotes/{quote_id}/accept", json=account)
    assert accepted.status_code == 200
    response = browser.post(base + "/credit-checkouts", json={**account, "quote_id": quote_id},
                            headers={"Idempotency-Key": f"it99-r4-s1-{mode}",
                                     "X-Forwarded-Host": "untrusted.example.test",
                                     "Forwarded": "host=untrusted.example.test;proto=http"})
    assert response.status_code == 201
    assert response.json()["checkout_url"] == destination
    (form, pending), = [call for call in calls if call != "account"]
    assert pending["merchant_environment"] == mode
    assert pending["merchant_account_id"] == merchant
    assert pending["accepted_quote"] == accepted.json()
    assert form["line_items[0][quantity]"] == ["1"]
    if mode == "production":
        assert form["line_items[0][price]"] == ["price_IT98Standard"]
        assert not any("[price_data]" in key for key in form)
    else:
        assert form["line_items[0][price_data][unit_amount]"] == ["210000"]
        assert form["line_items[0][price_data][currency]"] == ["usd"]
        assert "line_items[0][price]" not in form

    order = _read_purchase(response.json()["purchase_id"])
    for field, trusted_url in returns.items():
        assert form[field] == [trusted_url]
        landing = browser.get(form[field][0])
        assert landing.status_code == 200
        assert ledger() == (0, 0)
        assert _read_purchase(order["purchase_id"]) == order