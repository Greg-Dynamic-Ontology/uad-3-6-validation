"""IT-100R11S7: a case mismatch fails the evidence, not the pacing workflow.

The simulated host supplies completed results in the normalized finding
format governed by IT-100R5S2. The existing IT-100R9 coverage gate must
consume the worker's persisted outcomes, not independently invented passes.

All reports, sources and records are synthetic. No live QA host is used.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import sqlite3

import httpx

from app.railway_worker import CampaignWorker
from app.services import gse_constraint_sources as sources


ACCOUNT = "it100-r11s7-qa-account"
CAMPAIGN = "it100-r11s7-campaign"
ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
BUILD = "synthetic-candidate"
SPECIFICATION = sha256(b"synthetic reviewed specification").hexdigest()
SOURCE = "synthetic-source"
RULE = "area-minimum"
DELAY = 2.5


def _finding(path):
    return {
        "constraint_key": RULE,
        "message_id": "M1",
        "severity": "Fatal",
        "path": path,
    }


def _manifest(directory):
    cases = []
    for index, name in enumerate(("first", "second"), start=1):
        path = f"/MESSAGE/PROPERTY[{index}]/AREA"
        xml = f"<MESSAGE><PROPERTY><AREA>{index}</AREA></PROPERTY></MESSAGE>".encode()
        (directory / f"{name}.xml").write_bytes(xml)
        cases.append({
            "case_id": name,
            "source_id": SOURCE,
            "constraint_key": RULE,
            "occurrence_key": f"area-{index}",
            "variant": "invalid",
            "path": path,
            "status": "READY",
            "xml_path": f"{name}.xml",
            "xml_digest": sha256(xml).hexdigest(),
            "expected_findings": [_finding(path)],
        })
    matrix = [{
        "constraint_key": RULE,
        "source_id": SOURCE,
        "status": "APPLICABLE",
        "occurrences": [case["path"] for case in cases],
    }]
    manifest = directory / "manifest.json"
    manifest.write_text(json.dumps({
        "revision": SPECIFICATION,
        "matrix": matrix,
        "cases": cases,
    }), encoding="utf-8")
    return manifest, cases, matrix


def _final_result(name, findings):
    return {
        "cycle": {
            "customer_account_id": ACCOUNT,
            "validation_cycle_id": f"cycle-{name}",
            "current_validation_result_id": f"result-{name}",
        },
        "submissions": [{
            "validation_submission_id": f"submission-{name}",
            "package_name": f"{name}.xml",
        }],
        "current_result": {
            "validation_result_id": f"result-{name}",
            "validation_submission_id": f"submission-{name}",
            "validation_run": {
                "run_id": f"host-run-{name}",
                "package_name": f"{name}.xml",
                "data_validation_stage": "COMPLETED",
                # Both XML variants are deliberately invalid; a hosted
                # rejection is not itself a failed constraint test.
                "passed": False,
                "rejected": True,
                "findings": findings,
            },
        },
    }


def _receipts(storage):
    with closing(sqlite3.connect(storage.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {
            row["case_id"]: dict(row)
            for row in db.execute(
                "SELECT * FROM campaign_receipts WHERE run_id=?", (CAMPAIGN,),
            )
        }


def test_continue_after_a_constraint_mismatch(tmp_path):
    manifest, cases, matrix = _manifest(tmp_path)
    storage = (tmp_path / "worker.sqlite3").resolve()
    bearer = secrets.token_urlsafe(32)
    expected = {case["case_id"]: case["expected_findings"] for case in cases}
    observed = {
        # M's host result names the right rule but the wrong occurrence.
        "first": [_finding(cases[1]["path"])],
        # M+1's negative result matches its own reviewed target exactly.
        "second": expected["second"],
    }
    assert sources.assess_variant_outcome(
        expected_findings=expected["first"],
        report=_final_result("first", observed["first"])["current_result"]["validation_run"],
    )["status"] == "FAIL"
    assert sources.assess_variant_outcome(
        expected_findings=expected["second"],
        report=_final_result("second", observed["second"])["current_result"]["validation_run"],
    )["status"] == "PASS"

    posts = []
    now = 0.0

    def host(request):
        assert request.headers.get("Authorization") == "Bearer " + bearer
        assert request.url.params.get("customer_account_id") == ACCOUNT
        route = str(request.url).split("?", 1)[0]

        if request.method == "POST":
            assert route == ENDPOINT
            payload = json.loads(request.content)
            name = payload["package_name"].removesuffix(".xml")
            assert payload["xml_text"] == (tmp_path / f"{name}.xml").read_text()
            key = request.headers.get("Idempotency-Key")
            assert key and key not in {item[2] for item in posts}
            posts.append((now, name, key))
            assert len(posts) <= 2
            return httpx.Response(201, json={
                "customer_account_id": ACCOUNT,
                "validation_cycle_id": f"cycle-{name}",
            })

        assert request.method == "GET"
        assert route in (ENDPOINT + "/cycle-first", ENDPOINT + "/cycle-second")
        name = route.rsplit("/", 1)[-1].removeprefix("cycle-")
        assert name in {item[1] for item in posts}
        delivered_at = 8.0 if name == "first" else 15.0
        if now < delivered_at:
            return httpx.Response(202)
        return httpx.Response(200, json=_final_result(name, observed[name]))

    transport = httpx.MockTransport(host)
    worker = CampaignWorker(storage, bearer, transport)
    worker.start_run(run_id=CAMPAIGN, manifest_path=manifest, delay_seconds=DELAY)

    def advance(instance, at):
        nonlocal now
        now = at
        return instance.advance_run(run_id=CAMPAIGN, customer_account_id=ACCOUNT, now=at)

    advance(worker, 0.0)
    advance(worker, 6.0)
    first = advance(worker, 8.0)
    assert first["received_at"] == 8.0
    assert first["next_eligible_at"] == 10.5
    assert [(at, name) for at, name, _ in posts] == [(0.0, "first")]
    assert set(_receipts(storage)) == {"first"}
    first_saved = _receipts(storage)["first"]

    # A failed constraint test is a correlated final result. It starts the
    # ordinary delay, not an immediate retry, abandonment or early dispatch.
    restarted = CampaignWorker(storage, bearer, transport)
    for at in (8.5, 10.49):
        advance(restarted, at)
        assert [(instant, name) for instant, name, _ in posts] == [(0.0, "first")]
        assert _receipts(storage) == {"first": first_saved}
    advance(restarted, 10.5)
    assert [(at, name) for at, name, _ in posts] == [
        (0.0, "first"), (10.5, "second"),
    ]
    second = advance(restarted, 15.0)
    assert second["received_at"] == 15.0
    rows = _receipts(storage)
    assert set(rows) == {"first", "second"}
    assert rows["first"] == first_saved, "Later success must not rewrite M's evidence."

    evidence = {name: json.loads(row["result_json"]) for name, row in rows.items()}
    assert evidence["first"].get("outcome") == "FAIL", (
        "IT-100R11S7: persist FAIL for the mismatched reviewed finding, "
        "rather than treating all completed validations as passing evidence."
    )
    assert isinstance(evidence["first"].get("reason"), str)
    assert evidence["first"]["reason"].strip()
    assert evidence["second"].get("outcome") == "PASS", (
        "An exact expected negative finding is a passing test."
    )
    for name in ("first", "second"):
        result = evidence[name]
        assert result["expected_findings"] == expected[name]
        assert result["observed_findings"] == observed[name]
        assert result["validation_run"] == _final_result(
            name, observed[name]
        )["current_result"]["validation_run"]

    # Feed the actual persisted outcomes and traces to the existing governed
    # release gate. All build/specification inputs belong to this fixture.
    executions = [{
        "case_id": name,
        "run_id": result["validation_run"]["run_id"],
        "submission_id": result["submission_id"],
        "build": BUILD,
        "specification_digest": SPECIFICATION,
        "outcome": result["outcome"],
    } for name, result in evidence.items()]

    def gate(records):
        return sources.evaluate_coverage_gate(
            constraint_keys=[RULE], source_ids=[SOURCE], matrix=matrix,
            cases=cases, executions=records, exclusions=[], build=BUILD,
            specification_digest=SPECIFICATION,
        )

    # Counterfactual control: the fixture is otherwise eligible for approval.
    assert gate([dict(record, outcome="PASS") for record in executions])["status"] == "PASS"
    decision = gate(executions)
    assert decision["status"] == "BLOCKED"
    assert decision["passed_count"] == 1
    assert decision["required_count"] == 2
    assert any("first" in issue for issue in decision["issues"])
