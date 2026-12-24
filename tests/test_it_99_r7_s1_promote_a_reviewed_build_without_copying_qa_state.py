"""IT-99R7S1. Offline release contract with synthetic Railway services only."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json

from app import railway_routing


def test_promote_a_reviewed_build_without_copying_qa_state():
    reviewed = "sha256:" + sha256(b"reviewed application image").hexdigest()
    previous = "sha256:" + sha256(b"current production image").hexdigest()
    actor = "release-operator"
    services = {
        env: dict(
            artifact=previous if env == "production" else reviewed,
            configuration={"base": base, "database": env + "-volume"},
            data=[env + "-ledger"], credentials=[env + "-synthetic-key"],
            sessions=[env + "-session"], queued_jobs=[env + "-publication"],
        )
        for env, base in (("qa", "/uad-qa"), ("production", "/uad"))
    }
    before = deepcopy(services)
    deployments, records = [], []

    def deploy(*, target, artifact, configuration):
        # Only an immutable image and target configuration may cross this boundary.
        deployments.append((target, artifact, deepcopy(configuration)))
        services[target].update(artifact=artifact, configuration=configuration)

    promote = getattr(railway_routing, "promote_reviewed_build", None)
    assert callable(promote), "Missing reviewed-build promotion for Railway production"
    start = datetime.now(timezone.utc)
    promote(
        actor=actor, artifact=reviewed, qa_passed=True, production_approved=True,
        services=services, deploy=deploy, audit=records.append,
    )
    end = datetime.now(timezone.utc)

    assert deployments == [("production", reviewed, before["production"]["configuration"])]
    expected = deepcopy(before)
    expected["production"]["artifact"] = reviewed
    assert services == expected, "Only the production artifact may change"

    record, = records
    assert record["actor"] == actor
    assert record["target"] == "production"
    assert record["build"] == reviewed
    assert record["previous_version"] == previous
    assert start <= datetime.fromisoformat(record["time"]) <= end
    for field in ("data", "credentials", "sessions", "queued_jobs"):
        assert before["qa"][field][0] not in json.dumps(record)
