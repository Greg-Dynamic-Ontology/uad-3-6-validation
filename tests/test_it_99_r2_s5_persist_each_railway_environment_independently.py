"""IT-99R2S5. Offline Railway inventories and disk-backed synthetic RDF data.

Proposed verify_redeployment returns the approved StorageBinding or raises
ValueError for unsafe changes. A fresh RDFLib graph models a restarted service.
"""
from copy import deepcopy
import json

import pytest
from rdflib import Graph, Literal, URIRef

from app import railway_storage
from app.services.account_cycle_validation import CycleStore


@pytest.mark.parametrize("environment", ["production", "qa"])
def test_persist_each_railway_environment_independently(tmp_path, environment):
    before = {}
    for env in ("production", "qa"):
        volume = tmp_path / env / "sqlite"
        data = tmp_path / env / "graphdb"
        volume.mkdir(parents=True)
        data.mkdir()
        before[env] = dict(
            volume_id=f"{env}-sqlite", mount_path=volume, sqlite_path=volume / "ledger.sqlite3",
            repository_url=f"http://graphdb-{env}.railway.internal:7200/repositories/customers",
            graphdb_volume_id=f"{env}-rdf", graphdb_mount_path=data,
            sqlite_consumers=[f"{env}-app"], graphdb_consumers=[f"{env}-graphdb"],
            sqlite_public=False, graphdb_public=False,
            app_deployment_id=f"{env}-app-v1", graphdb_deployment_id=f"{env}-graphdb-v1",
        )

    for env, target in before.items():
        binding = railway_storage.bind_storage(environment=env, inventory=before)
        store = binding.sqlite(binding.sqlite_path)
        CycleStore(store).initialize()
        with store.connection() as db:
            db.execute("INSERT INTO cv_credit_history(document) VALUES (?)",
                       (json.dumps({"fixture": env}),))
        graph = Graph()
        graph.add((URIRef("urn:event:1"), URIRef("urn:fixture"), Literal(env)))
        graph.serialize(destination=target["graphdb_mount_path"] / "customers.ttl", format="turtle")

    after = deepcopy(before)
    after[environment].update(app_deployment_id=f"{environment}-app-v2",
                              graphdb_deployment_id=f"{environment}-graphdb-v2")
    verify = getattr(railway_storage, "verify_redeployment", None)
    assert callable(verify), "Missing Railway storage continuity and isolation check"
    restarted = verify(environment=environment, before=before, after=after)
    target = after[environment]
    assert restarted.volume_id == before[environment]["volume_id"]
    assert restarted.repository_url == before[environment]["repository_url"]
    with restarted.sqlite(restarted.sqlite_path).connection() as db:
        rows = db.execute("SELECT document FROM cv_credit_history").fetchall()
        assert [json.loads(row[0]) for row in rows] == [{"fixture": environment}]
    restored = Graph().parse(target["graphdb_mount_path"] / "customers.ttl", format="turtle")
    assert set(restored) == {(URIRef("urn:event:1"), URIRef("urn:fixture"), Literal(environment))}

    peer = "qa" if environment == "production" else "production"
    for field, value in (
        ("volume_id", "replacement"), ("graphdb_volume_id", "replacement"),
        ("sqlite_path", target["mount_path"] / "empty.sqlite3"),
        ("graphdb_mount_path", before[peer]["graphdb_mount_path"]),
        ("repository_url", target["repository_url"] + "-empty"),
        ("sqlite_public", True), ("graphdb_public", True),
        ("sqlite_consumers", [f"{environment}-app", f"{peer}-app"]),
        ("graphdb_consumers", [f"{environment}-graphdb", f"{peer}-graphdb"]),
        ("sqlite_consumers", [f"{environment}-app", "it-100-worker"]),
        ("graphdb_consumers", [f"{environment}-graphdb", "it-100-worker"]),
    ):
        unsafe = deepcopy(after)
        unsafe[environment][field] = value
        with pytest.raises(ValueError):
            verify(environment=environment, before=before, after=unsafe)