"""IT-95R1S2. Keep ambiguous sandbox checkouts pending for billing review."""
from urllib.parse import parse_qs

import httpx
import pytest

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r2_s1_start_hosted_checkout_for_selected_account_and_package import (
    _credits, _read_purchase,
)
from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import (
    ACCOUNT_ID, DESTINATION, MERCHANT_ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize("mismatch", ["purchase", "merchant"])
def test_refuse_ambiguous_checkout_recovery(billing_client, sandbox, monkeypatch, mismatch):
    assert entry._checkout_provider is None
    CycleStore().initialize()
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    assert billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account).status_code == 200
    original = httpx.HTTPTransport.handle_request
    session = {}
    writes = []
    rejected = []

    def transport(client, request):
        if request.method == "GET":
            response = original(client, request)
            if session and mismatch == "merchant":
                rejected.append("merchant")
                return httpx.Response(200, json={**response.json(), "id": "acct_OtherMerchant"})
            return response
        assert request.method == "POST" and request.url.path == "/v1/checkout/sessions"
        writes.append((request.headers["idempotency-key"], parse_qs(request.read().decode())))
        if not session:
            session.update(original(client, request).json())
            raise httpx.ReadTimeout("Lost original checkout response", request=request)
        assert writes[-1] == writes[0]
        rejected.append("purchase")
        return httpx.Response(200, json={**session, "client_reference_id": "unrelated-purchase"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)

    def checkout():
        return billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id},
                                   headers={"Idempotency-Key": "ambiguous-it95"})

    assert checkout().status_code == 503
    purchase_id = session["client_reference_id"]
    pending = _read_purchase(purchase_id)
    assert pending["merchant_account_id"] == MERCHANT_ACCOUNT_ID
    assert not pending["checkout_id"] and not pending["checkout_url"]
    retry = checkout()
    assert rejected == [mismatch]
    assert len(writes) == (1 if mismatch == "merchant" else 2)
    assert not retry.is_success and DESTINATION not in retry.text
    assert _credits() == ([], [])
    with CustomerValidationStore().connection() as db:
        assert db.execute("SELECT count(*) FROM credit_purchases").fetchone()[0] == 1

    path = f"/credit-purchases/{purchase_id}"
    denied = billing_client.get(path, params={"customer_account_id": "other-account"})
    assert denied.status_code in (403, 404) and purchase_id not in denied.text
    review = billing_client.get(path, params=account)
    assert review.status_code == 200
    saved = _read_purchase(purchase_id)
    assert saved["status"] == "pending" and not saved["checkout_id"] and not saved["checkout_url"]
    assert saved["accepted_quote"] == pending["accepted_quote"]
    # Use the existing purchase failure field so a billing administrator can
    # distinguish an unresolved binding from a transient network interruption.
    failure = saved.get("checkout_failure")
    assert failure and failure.get("code") == "checkout_reconciliation_required", (
        "Ambiguous provider evidence left no durable checkout review indication"
    )
    assert review.json()["checkout_failure"] == failure
    assert DESTINATION not in review.text and "unrelated-purchase" not in review.text
    assert not checkout().is_success
    assert rejected == [mismatch]
    assert _credits() == ([], [])
