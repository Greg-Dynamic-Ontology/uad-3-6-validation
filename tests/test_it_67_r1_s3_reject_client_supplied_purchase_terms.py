"""IT-67R1S3: reject substituted terms at existing purchase-quote boundaries.

Covers quote creation and acceptance, separately for price, currency and quantity.
Uses the isolated billing-account fixture and real application handlers/storage.
Snapshots only this test's temporary database, including all tables and records.
No payment provider/checkout exists yet: provider-side non-initiation must also
be verified when IT-67R2S1 introduces that boundary. This test does not claim
coverage of an unimplemented checkout endpoint.
"""

import sqlite3

import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, billing_client,
)


def _snapshot():
    path = CustomerValidationStore().path
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        return tuple(db.iterdump())


@pytest.mark.parametrize("operation", ["create", "accept"])
@pytest.mark.parametrize(
    "field, substituted",
    [("price_cents", 1), ("currency", "EUR"), ("quantity", 1000000)],
    ids=["changed-price", "changed-currency", "changed-quantity"],
)
def test_it_67_r1_s3_reject_client_supplied_purchase_terms(
    billing_client, operation, field, substituted,
):
    # Establish a valid package selection through the real server first.
    response = billing_client.post("/credit-quotes", json={
        "customer_account_id": ACCOUNT_ID, "package_id": "uad-credits-100",
    })
    assert response.status_code == 201, "SETUP: valid package selection must work."
    quote = response.json()
    assert quote["price_cents"] == 50000
    assert quote["currency"] == "USD"
    assert quote["quantity"] == 100
    assert quote["status"] == "offered"
    assert quote.get("accepted_at") is None

    payload = {"customer_account_id": ACCOUNT_ID, field: substituted}
    if operation == "create":
        url = "/credit-quotes"
        payload["package_id"] = quote["package_id"]
    else:
        url = f"/credit-quotes/{quote['quote_id']}/accept"

    before = _snapshot()
    rejected = billing_client.post(url, json=payload)
    assert rejected.status_code in {400, 409, 422}, (
        f"IT-67R1S3: reject substituted {field} during {operation}; "
        f"got HTTP {rejected.status_code}."
    )
    # A missing endpoint, authorization failure, or unrelated setup error must
    # not masquerade as rejection of the inconsistent purchase terms.
    assert field in rejected.text, "The rejection must identify the substituted field."
    assert "location" not in rejected.headers, "Do not redirect rejected terms to checkout."
    assert _snapshot() == before, (
        "Rejected terms must not create or change quotes, purchases, payments, "
        "credits, or issuance records in the isolated store."
    )
    saved = billing_client.get(
        f"/credit-quotes/{quote['quote_id']}",
        params={"customer_account_id": ACCOUNT_ID},
    )
    assert saved.status_code == 200
    assert saved.json() == quote, "The originally offered quote must remain unchanged."

    # Prove this is rejection of substituted terms, not a blanket inability to
    # accept any purchase quote. Valid acceptance still uses the server terms.
    accepted = billing_client.post(
        f"/credit-quotes/{quote['quote_id']}/accept",
        json={"customer_account_id": ACCOUNT_ID},
    )
    assert accepted.status_code == 200
    accepted = accepted.json()
    assert accepted["status"] == "accepted"
    for name in ("quote_id", "customer_account_id", "package_id", "quantity",
                 "price_cents", "currency", "catalog_version", "expires_at"):
        assert accepted[name] == quote[name]
