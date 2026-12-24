"""IT-99R8S1. Offline, read-only deployment evidence for one Railway target."""
from copy import deepcopy
import socket
import sqlite3

import httpx
import pytest

from app import railway_routing


@pytest.mark.parametrize("environment", ["qa", "production"])
@pytest.mark.parametrize("core_ok,stripe_ok", [
    (True, True), (True, False), (False, True),
], ids=["both-ready", "checkout-unavailable", "core-unavailable"])
def test_check_each_deployment_independently(
    tmp_path, monkeypatch, environment, core_ok, stripe_ok,
):
    inventory = {}
    for name, prefix in (("qa", "/uad-qa"), ("production", "/uad")):
        mount = tmp_path / name
        mount.mkdir()
        base = "https://dynamicontology.com" + prefix
        inventory[name] = dict(
            build=f"candidate-{name}-42", base_url=base,
            workos_callback=base + "/auth/callback",
            volume_id=f"{name}-volume", mount_path=mount,
            sqlite_path=mount / "customer.sqlite3",
            repository_url=f"http://graphdb-{name}.railway.internal:7200/repositories/customers",
        )
    original = deepcopy(inventory)
    target = original[environment]
    requests, checks = [], []

    def forbidden(*args, **kwargs):
        pytest.fail("Readiness must not contact live services or open the application ledger")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)

    def health(request):
        requests.append((request.method, str(request.url)))
        assert request.method == "GET" and not request.content
        assert str(request.url) == target["base_url"] + "/health"
        return httpx.Response(200 if core_ok else 503, json={
            "status": "ok" if core_ok else "unavailable", "uad_version": "3.6",
        })

    def checkout_ready(name):
        # Read-only IT-98 readiness evidence, never a payment or webhook operation.
        checks.append(name)
        assert name == environment
        return stripe_ok

    check = getattr(railway_routing, "check_deployment_readiness", None)
    assert callable(check), "Missing independent deployment readiness evidence"
    evidence = check(environment=environment, inventory=inventory,
                     transport=httpx.MockTransport(health), checkout_ready=checkout_ready)

    assert requests == [("GET", target["base_url"] + "/health")]
    assert checks == [environment]
    assert evidence["environment"] == environment
    for key in ("build", "base_url", "workos_callback", "volume_id", "repository_url"):
        assert evidence[key] == target[key]
    assert evidence["sqlite_path"] == str(target["sqlite_path"])
    assert evidence["core_healthy"] is core_ok
    assert evidence["stripe_checkout_ready"] is stripe_ok
    assert inventory == original
    assert all(not any(item["mount_path"].iterdir()) for item in inventory.values())
