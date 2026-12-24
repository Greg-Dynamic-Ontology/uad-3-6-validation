"""Healthy production hosting must not enable sales or certify live Stripe LQAS."""
import socket

import httpx
import pytest

from tests.test_it_82_r1_s1_create_hosted_checkout_through_configured_integration import USER_ID
from app.railway_routing import check_deployment_readiness
from app.services.account_cycle_validation import CycleStore
from tests.test_it_98_r1_s1_bind_checkout_to_one_environment import (
    ACCOUNT_ID, billing_client, sandbox,
)


@pytest.mark.parametrize("sandbox", ["production"], indirect=True)
def test_keep_live_sales_disabled_until_it_98_is_ready(
    sandbox, billing_client, tmp_path, monkeypatch,
):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected network connection during offline readiness review")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    mode, _, _, provider_calls = sandbox
    assert mode == "production"
    ledger = CycleStore()
    ledger.initialize()
    with ledger.store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)", (ACCOUNT_ID, USER_ID))
        db.execute("INSERT INTO account_validation_cycles VALUES (?, ?, ?)",
                   ("saved-report", ACCOUNT_ID, "passed-and-closed"))

    inventory = {}
    for name, prefix in (("production", "/uad"), ("qa", "/uad-qa")):
        base = "https://dynamicontology.com" + prefix
        path = ledger.store.path if name == "production" else tmp_path / "qa" / "qa.sqlite3"
        inventory[name] = dict(
            build=f"{name}-candidate", base_url=base, workos_callback=base + "/auth/callback",
            volume_id=name, mount_path=path.parent, sqlite_path=path,
            repository_url=f"http://graphdb-{name}.railway.internal:7200/repositories/customers",
        )

    evidence = check_deployment_readiness(
        environment="production", inventory=inventory, checkout_ready=lambda name: False,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"status": "ok"})),
    )
    assert evidence["core_healthy"] is True
    assert evidence["stripe_checkout_ready"] is False
    assert not evidence.get("live_stripe_lqas_passed")
    # Proposed trusted ASGI deployment state, never supplied by the customer.
    billing_client.app_state["deployment_readiness"] = evidence
    account = {"customer_account_id": ACCOUNT_ID}
    selected = billing_client.post("/credit-quotes", json={**account, "package_id": "uad-credits-500"})
    assert selected.status_code == 201
    quote_id = selected.json()["quote_id"]
    assert billing_client.post(f"/credit-quotes/{quote_id}/accept", json=account).status_code == 200
    before = list(provider_calls)
    checkout = billing_client.post("/credit-checkouts", json={**account, "quote_id": quote_id},
                                   headers={"Idempotency-Key": "readiness-review"})
    history = billing_client.get("/validation-cycles", params=account)
    assert history.status_code == 200
    assert {"validation_cycle_id": "saved-report", "state": "passed-and-closed"} in history.json()["cycles"]
    assert checkout.status_code in (409, 503), "Failed IT-98 readiness must block live checkout"
    assert "checkout_url" not in checkout.json()
    assert provider_calls == before, "Refuse the request before contacting Stripe"
