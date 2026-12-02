"""IT-67R1S2: preserve accepted quote terms across catalog changes.

Proposed API contract (all requests require account authorization):
POST /credit-quotes: {customer_account_id, package_id} -> 201 quote
GET /credit-quotes/{quote_id}?customer_account_id=... -> 200 quote
POST /credit-quotes/{quote_id}/accept: {customer_account_id} -> 200 quote
Acceptance of an expired quote -> 409 {detail: {code: quote_expired}}.

A quote contains quote_id, customer_account_id, package_id, quantity,
price_cents, currency, catalog_version, created_at, expires_at, status,
and accepted_at. Status is offered or accepted; acceptance is explicit.
Expiry prevents reuse even when status records historical acceptance.

Uses the existing isolated billing-account fixture. Only external identity,
clock, validity configuration, and catalog configuration are controlled.
No quote responses or persistence operations are mocked. No live payment,
WorkOS login, server, or development credits are required.

The proposed _quote_now and _QUOTE_VALIDITY_SECONDS seams belong to
customer_validation_entry. The 15-minute setting is test configuration,
not a decision about the production quote lifetime.
"""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID,
    billing_client,
)


TERMS = ("customer_account_id", "package_id", "quantity", "price_cents",
         "currency", "catalog_version")


def _time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None, "Quote times must include a timezone."
    return parsed


def _terms(quote):
    return {key: quote[key] for key in TERMS}


def _create(client, package_id):
    response = client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": package_id,
    })
    assert response.status_code == 201, (
        "IT-67R1S2: the billing administrator must be able to record a "
        f"server-priced purchase quote; got HTTP {response.status_code}."
    )
    quote = response.json()
    assert isinstance(quote["quote_id"], str) and quote["quote_id"].strip()
    assert quote["status"] == "offered"
    assert quote.get("accepted_at") is None
    assert type(quote["price_cents"]) is int
    assert type(quote["quantity"]) is int
    return quote


def _accept(client, quote_id):
    return client.post(f"/credit-quotes/{quote_id}/accept", json={
        "customer_account_id": ACCOUNT_ID,
    })


def _get(client, quote_id):
    response = client.get(f"/credit-quotes/{quote_id}", params={
        "customer_account_id": ACCOUNT_ID,
    })
    assert response.status_code == 200, "Recorded quotes must remain retrievable."
    return response.json()


def test_it_67_r1_s2_preserve_accepted_quote_when_catalog_prices_change(
    billing_client, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    start = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
    clock = [start]
    lifetime = 900
    # These proposed seams do not mask missing quote behavior: the request
    # below must reach a real implementation and persist its own records.
    monkeypatch.setattr(entry, "_quote_now", lambda: clock[0], raising=False)
    monkeypatch.setattr(entry, "_QUOTE_VALIDITY_SECONDS", lifetime, raising=False)
    monkeypatch.setattr(entry, "_CREDIT_CATALOG_VERSION", "it67-test-v1")
    monkeypatch.setattr(entry, "_CREDIT_CATALOG_CURRENCY", "USD")
    monkeypatch.setattr(entry, "_CREDIT_PACKAGES", (
        ("uad-credits-100", 100, 50000),
        ("uad-credits-500", 500, 210000),
        ("uad-credits-1000", 1000, 400000),
    ))

    original = _create(billing_client, "uad-credits-100")
    old_terms = {
        "customer_account_id": ACCOUNT_ID,
        "package_id": "uad-credits-100",
        "quantity": 100,
        "price_cents": 50000,
        "currency": "USD",
        "catalog_version": "it67-test-v1",
    }
    assert _terms(original) == old_terms
    assert _time(original["created_at"]) == start
    expires = start + timedelta(seconds=lifetime)
    assert _time(original["expires_at"]) == expires

    clock[0] = start + timedelta(seconds=10)
    response = _accept(billing_client, original["quote_id"])
    assert response.status_code == 200
    accepted = response.json()
    assert accepted["quote_id"] == original["quote_id"]
    assert _terms(accepted) == old_terms
    assert accepted["status"] == "accepted"
    assert _time(accepted["accepted_at"]) == clock[0]
    assert accepted["created_at"] == original["created_at"]
    assert accepted["expires_at"] == original["expires_at"]

    # Publish different terms for the SAME package, not a replacement package.
    monkeypatch.setattr(entry, "_CREDIT_CATALOG_VERSION", "it67-test-v2")
    monkeypatch.setattr(entry, "_CREDIT_PACKAGES", (
        ("uad-credits-100", 100, 55000),
        ("uad-credits-500", 500, 210000),
        ("uad-credits-1000", 1000, 400000),
    ))
    clock[0] = expires - timedelta(seconds=1)
    # A separate HTTP client must retrieve the recorded terms.
    with TestClient(billing_client.app, follow_redirects=False) as reader:
        assert _get(reader, original["quote_id"]) == accepted
    repeated = _accept(billing_client, original["quote_id"])
    assert repeated.status_code == 200
    assert repeated.json() == accepted, "Reacceptance must not reprice or extend the quote."

    new_quote = _create(billing_client, "uad-credits-100")
    new_terms = dict(old_terms, price_cents=55000, catalog_version="it67-test-v2")
    assert _terms(new_quote) == new_terms
    assert new_quote["quote_id"] != original["quote_id"]
    assert _time(new_quote["created_at"]) == clock[0]
    assert _time(new_quote["expires_at"]) == clock[0] + timedelta(seconds=lifetime)

    clock[0] = expires  # Validity ends at expires_at, not one second later.
    expired = _accept(billing_client, original["quote_id"])
    assert expired.status_code == 409, "An expired quote must require a new quote."
    assert expired.json()["detail"]["code"] == "quote_expired"
    assert _get(billing_client, original["quote_id"]) == accepted, (
        "Expiry must preserve the historical accepted quote and its terms."
    )
    assert _get(billing_client, new_quote["quote_id"]) == new_quote, (
        "Rejecting an expired quote must not silently accept another quote."
    )
    replacement = _accept(billing_client, new_quote["quote_id"])
    assert replacement.status_code == 200
    replacement = replacement.json()
    assert replacement["quote_id"] == new_quote["quote_id"]
    assert _terms(replacement) == new_terms
    assert replacement["status"] == "accepted"
    assert _time(replacement["accepted_at"]) == clock[0]
    assert replacement["expires_at"] == new_quote["expires_at"]
    assert _get(billing_client, new_quote["quote_id"]) == replacement
    assert _get(billing_client, original["quote_id"]) == accepted
