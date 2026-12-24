"""IT-99R2S2. Reject unsafe Railway bindings before any storage or job startup.

Proposed deployment inputs: UAD_RAILWAY_STORAGE_INVENTORY is trusted JSON
metadata, UAD_GRAPHDB_REPOSITORY_URL selects the runtime repository.
"""
import asyncio
from contextlib import asynccontextmanager, nullcontext
import json
import socket
import sqlite3

from fastapi import FastAPI
import pytest

from app import main


@pytest.mark.parametrize("defect,component", [
    ("sqlite-alias", "sqlite"),
    ("crossed-repository", "graphdb"),
    ("missing-database", "sqlite"),
    ("unknown-environment", "environment"),
])
def test_stop_before_opening_an_unsafe_data_target(
    defect, component, monkeypatch, tmp_path, caplog, capsys,
):
    inventory = {}
    for env in ("production", "qa"):
        mount = tmp_path / env
        mount.mkdir()
        inventory[env] = dict(volume_id=f"volume-{env}", mount_path=mount,
                              sqlite_path=mount / "customer.sqlite3",
                              repository_url=f"http://graphdb-{env}.example.test:7200/repositories/customers")
    prod, qa = inventory["production"], inventory["qa"]
    # Leave the approved inventory intact and misconfigure only the running service.
    secret = "synthetic-secret-IT99R2S2"
    monkeypatch.setenv("UAD_RAILWAY_STORAGE_INVENTORY", json.dumps(inventory, default=str))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "qa")
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(qa["sqlite_path"]))
    monkeypatch.setenv("UAD_GRAPHDB_REPOSITORY_URL", qa["repository_url"])
    monkeypatch.setenv("WORKOS_API_KEY", secret)
    monkeypatch.delenv("UAD_PAYMENT_PAYOUT_DESTINATION_ID", raising=False)
    if defect == "sqlite-alias":
        prod["sqlite_path"].touch()
        qa["sqlite_path"].hardlink_to(prod["sqlite_path"])
        assert qa["sqlite_path"].samefile(prod["sqlite_path"])
    elif defect == "crossed-repository":
        monkeypatch.setenv("UAD_GRAPHDB_REPOSITORY_URL", prod["repository_url"])
    elif defect == "missing-database":
        monkeypatch.delenv("UAD_CUSTOMER_STORE")
    else:
        monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "unknown-" + secret)

    reached = []
    app = FastAPI()
    app.state.startup_configuration_file = tmp_path / "startup.ttl"
    endpoint = qa["repository_url"].split("/repositories/")[0]
    app.state.startup_configuration_file.write_text(
        "@prefix cfg: <https://dynamicontology.com/uad36/configuration#> .\n"
        f"<urn:qa> a cfg:ApplicationConfiguration ; cfg:graphdbEndpoint <{endpoint}> .\n",
        encoding="utf-8",
    )

    def unexpected_sqlite(*args, **kwargs):
        pytest.fail("SQLite opened before rejection of unsafe storage")

    @asynccontextmanager
    async def downstream(application):
        reached.append("downstream startup")
        yield {}

    monkeypatch.setattr(sqlite3, "connect", unexpected_sqlite)
    monkeypatch.setattr(main, "_protect_shared_process", lambda: None)
    monkeypatch.setattr(main, "_active_credentials", lambda application: nullcontext({"WORKOS_API_KEY": secret}))
    monkeypatch.setattr(main, "verify_graphdb_availability", lambda path: reached.append("GraphDB probe"))
    monkeypatch.setattr(main, "_existing_lifespan", downstream)

    async def start():
        # Install the guard after Windows creates the event loop socket pair.
        def offline(*args, **kwargs):
            pytest.fail("Unexpected network access during startup")

        monkeypatch.setattr(socket.socket, "connect", offline)
        monkeypatch.setattr(socket.socket, "connect_ex", offline)
        async with main.application_lifespan(app):
            reached.append("ready")

    rejection = None
    try:
        asyncio.run(start())
    except (ValueError, RuntimeError) as error:
        rejection = str(error)
    output = capsys.readouterr()
    assert not reached, f"Unsafe {defect} reached {reached}"
    assert rejection and component in rejection.lower()
    assert secret not in rejection + caplog.text + output.out + output.err
    assert not list(tmp_path.rglob("*.sqlite3-journal"))
