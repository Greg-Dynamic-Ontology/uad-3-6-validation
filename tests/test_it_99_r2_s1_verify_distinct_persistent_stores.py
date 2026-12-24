"""IT-99R2S1. Exercise proposed Railway storage bindings without live infrastructure."""
from importlib import import_module
from importlib.util import find_spec
import socket

import pytest
from rdflib import Graph, Literal, URIRef

from app.adapters.customer_rdf_store import CustomerRdfStore


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Storage isolation tests must not open external connections")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    targets = {}
    repositories = {}
    for env in ("production", "qa"):
        volume = tmp_path / env
        volume.mkdir()
        url = f"http://graphdb-{env}.example.test:7200/repositories/customers"
        targets[env] = dict(volume_id=f"volume-{env}", mount_path=volume,
                            sqlite_path=volume / "customer.sqlite3", repository_url=url)
        repositories[url] = Graph()

    def apply(store, *, additions, removals, actor_id):
        graph = repositories[store.repository_url]
        graph -= removals
        graph += additions

    monkeypatch.setattr(CustomerRdfStore, "apply_change", apply)
    monkeypatch.setattr(CustomerRdfStore, "retrieve", lambda store: repositories[store.repository_url])
    return targets


def bind(environment, inventory):
    module = "app.railway_storage"
    assert find_spec(module) is not None, "Missing environment-scoped Railway storage bindings"
    return import_module(module).bind_storage(environment=environment, inventory=inventory)


def test_distinct_persistent_targets(inventory):
    runtimes = {env: bind(env, inventory) for env in inventory}
    for env, runtime in runtimes.items():
        assert runtime.volume_id == inventory[env]["volume_id"]
        assert runtime.sqlite_path == inventory[env]["sqlite_path"].resolve()
        assert runtime.repository_url == inventory[env]["repository_url"]
        assert runtime.sqlite_path.is_relative_to(inventory[env]["mount_path"].resolve())
    for attribute in ("volume_id", "sqlite_path", "repository_url"):
        assert getattr(runtimes["production"], attribute) != getattr(runtimes["qa"], attribute)


def exercise(runtime, target, component, operation, value):
    if component == "sqlite":
        with runtime.sqlite(target["sqlite_path"]).connection() as db:
            if operation == "write":
                db.execute("INSERT INTO entry_accounts VALUES ('probe', ?, 1) "
                           "ON CONFLICT(customer_account_id) DO UPDATE SET label=excluded.label", (value,))
            return db.execute("SELECT label FROM entry_accounts WHERE customer_account_id='probe'").fetchone()[0]

    store = runtime.graphdb(target["repository_url"], graph_iri="urn:uad:test:customers")
    subject, predicate = URIRef("urn:uad:test:probe"), URIRef("urn:uad:test:environment")
    if operation == "write":
        additions = Graph()
        additions.add((subject, predicate, Literal(value)))
        store.apply_change(additions=additions, removals=Graph(), actor_id="urn:uad:test:operator")
    return str(store.retrieve().value(subject, predicate))


@pytest.mark.parametrize("environment,other", [("production", "qa"), ("qa", "production")])
@pytest.mark.parametrize("component", ["sqlite", "graphdb"])
def test_runtime_can_only_read_and_write_its_own_store(inventory, environment, other, component):
    runtime = bind(environment, inventory)
    peer = bind(other, inventory)
    for owner, env in ((runtime, environment), (peer, other)):
        assert exercise(owner, inventory[env], component, "write", env) == env
        assert exercise(owner, inventory[env], component, "read", env) == env

    for operation in ("read", "write"):
        with pytest.raises(PermissionError):
            exercise(runtime, inventory[other], component, operation, environment)
    assert exercise(peer, inventory[other], component, "read", other) == other
