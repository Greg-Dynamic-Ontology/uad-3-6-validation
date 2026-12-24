"""Offline release review of synthetic Railway service and storage bindings."""
from copy import deepcopy
import json

import pytest

from app import railway_routing


SECRET = "synthetic-private-inventory-value"


@pytest.fixture
def inventory(tmp_path):
    services = {}
    for env, base in (("production", "/uad"), ("qa", "/uad-qa")):
        mount = tmp_path / env / "sqlite"
        graph = f"{env}-graphdb"
        services[env] = dict(
            build=f"candidate-{env}", base_url="https://dynamicontology.com" + base,
            routing_target=f"{env}-app", app_deployment_id=f"{env}-app-v1",
            volume_id=f"{env}-sqlite", mount_path=mount, sqlite_path=mount / "ledger.sqlite3",
            sqlite_consumers=[f"{env}-app"], sqlite_public=False,
            graphdb_service=graph, graphdb_deployment_id=f"{graph}-v1",
            repository_url=f"http://{graph}.railway.internal:7200/repositories/customers",
            graphdb_volume_id=f"{env}-rdf", graphdb_mount_path=tmp_path / env / "rdf",
            graphdb_consumers=[graph], graphdb_public=False,
            variables={"API_KEY": SECRET},
        )
    services["worker"] = dict(service="campaign-worker", target=services["qa"]["base_url"],
                              variables={"UAD_WORKER_TOKEN": SECRET})
    return services


def review(inventory, caplog, capsys):
    check = getattr(railway_routing, "review_deployment_inventory", None)
    assert callable(check), "Missing pre-release Railway inventory review"
    before = deepcopy(inventory)
    result = check(inventory=inventory)
    output = capsys.readouterr()
    assert SECRET not in json.dumps(result) + caplog.text + output.out + output.err
    assert inventory == before
    return result


def test_record_both_deployments_and_the_separate_qa_worker(inventory, caplog, capsys):
    result = review(inventory, caplog, capsys)
    assert result["accepted"] is True and not result["errors"]
    for env in ("production", "qa"):
        evidence = result["environments"][env]
        for key in ("build", "base_url", "routing_target", "volume_id", "graphdb_service"):
            assert evidence[key] == inventory[env][key]
    assert result["worker"]["service"] == inventory["worker"]["service"]
    assert result["worker"]["target"] == inventory["qa"]["base_url"]


@pytest.mark.parametrize("component,key", [
    ("production", "build"), ("qa", "routing_target"), ("production", "volume_id"),
    ("qa", "graphdb_service"), ("worker", "service"), ("worker", "target"),
])
def test_missing_binding_blocks_release(inventory, caplog, capsys, component, key):
    del inventory[component][key]
    result = review(inventory, caplog, capsys)
    assert result["accepted"] is False and result["errors"]


@pytest.mark.parametrize("defect", [
    "swapped-routes", "swapped-graphdb", "crossed-volume", "public-graphdb",
    "production-worker", "qa-web-worker", "production-web-worker", "credential-in-url",
])
def test_unsafe_binding_blocks_release(inventory, caplog, capsys, defect):
    prod, qa, worker = (inventory[key] for key in ("production", "qa", "worker"))
    if defect == "swapped-routes":
        prod["routing_target"], qa["routing_target"] = qa["routing_target"], prod["routing_target"]
    elif defect == "swapped-graphdb":
        prod["repository_url"], qa["repository_url"] = qa["repository_url"], prod["repository_url"]
    elif defect == "crossed-volume":
        prod["sqlite_consumers"] = [qa["routing_target"]]
    elif defect == "public-graphdb":
        qa["graphdb_public"] = True
    elif defect == "production-worker":
        worker["target"] = prod["base_url"]
    elif defect == "qa-web-worker":
        worker["service"] = qa["routing_target"]
    elif defect == "production-web-worker":
        worker["service"] = prod["routing_target"]
    elif defect == "credential-in-url":
        worker["target"] += "?token=" + SECRET
    result = review(inventory, caplog, capsys)
    assert result["accepted"] is False and result["errors"]
