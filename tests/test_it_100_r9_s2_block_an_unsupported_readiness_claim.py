"""IT-100R9S2. Each readiness gap must close the gate and identify its scope."""
from hashlib import sha256

import pytest

from app.services import gse_constraint_sources as sources


@pytest.mark.parametrize("gap", [
    "failed-required-case",
    "blocked-required-case",
    "missing-occurrence",
    "unimplemented-rule",
    "unapproved-exclusion",
    "another-build",
    "no-executable-coverage",
])
def test_block_an_unsupported_readiness_claim(gap):
    digest = sha256(b"reviewed specification").hexdigest()
    pair = {"constraint_key": "area-minimum", "source_id": "agency-source-17"}
    row = {**pair, "status": "APPLICABLE", "occurrences": ["area-1"]}
    case = {**pair, "case_id": "case-42", "occurrence_key": "area-1", "variant": "invalid"}
    result = {
        "case_id": case["case_id"], "run_id": "run-1", "submission_id": "submission-9",
        "outcome": "PASS", "build": "candidate", "specification_digest": digest,
    }
    cases, executions, exclusions = [case], [result], []
    if gap == "failed-required-case":
        result["outcome"] = "FAIL"
    elif gap == "blocked-required-case":
        result["outcome"] = "BLOCKED"
    elif gap == "missing-occurrence":
        row["occurrences"].append("area-2")
    elif gap == "unimplemented-rule":
        row.update(status="NOT IMPLEMENTED", reason="No generator for this rule")
        cases, executions = [], []
    elif gap == "another-build":
        result["build"] = "older-build"
    else:
        # A fully reviewed exclusion of the only case still cannot establish readiness.
        executions = []
        exclusions = [{
            "scope": case["case_id"], "rationale": "Fixture exception",
            "approver": "" if gap == "unapproved-exclusion" else "qa-reviewer",
            "approval_date": "2026-10-01",
        }]

    report = sources.evaluate_coverage_gate(
        constraint_keys=[pair["constraint_key"]], source_ids=[pair["source_id"]],
        matrix=[row], cases=cases, executions=executions, exclusions=exclusions,
        build="candidate", specification_digest=digest,
    )

    assert report["status"] == "BLOCKED"
    assert any(
        case["case_id"] in issue
        or (pair["constraint_key"] in issue and pair["source_id"] in issue)
        for issue in report["issues"]
    ), report["issues"]
