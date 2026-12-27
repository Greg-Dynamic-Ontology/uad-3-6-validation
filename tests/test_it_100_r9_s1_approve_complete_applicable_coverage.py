"""IT-100R9S1. Approve complete, traceable coverage after reviewed exclusions."""
from hashlib import sha256
from itertools import product

from app.services import gse_constraint_sources as sources


def complete_report():
    rules = ["area-minimum", "area-maximum"]
    identities = ["fannie-sample", "freddie-sample"]
    digest = sha256(b"approved specification").hexdigest()
    matrix, cases, executions, exclusions = [], [], [], []
    for rule, source in product(rules, identities):
        occurrence = f"{source}-area-1"
        pair = {"source_id": source, "constraint_key": rule}
        matrix.append({**pair, "status": "APPLICABLE", "occurrences": [occurrence]})
        for variant in ("valid", "invalid"):
            key = f"{source}-{rule}-{variant}"
            cases.append({**pair, "case_id": key, "occurrence_key": occurrence, "variant": variant})
            if source == "freddie-sample" and variant == "invalid":
                exclusions.append({
                    "scope": key, "rationale": f"Reviewed fixture exception for {rule}",
                    "approver": "qa-reviewer", "approval_date": "2026-10-01",
                })
            else:
                executions.append({
                    "case_id": key, "run_id": "run-1", "submission_id": f"submission-{key}",
                    "build": "candidate-4", "specification_digest": digest, "outcome": "PASS",
                })

    return sources.evaluate_coverage_gate(
        constraint_keys=rules, source_ids=identities, matrix=matrix, cases=cases,
        executions=executions, exclusions=exclusions, build="candidate-4",
        specification_digest=digest,
    )


def test_complete_matrix_and_traceable_required_passes_open_the_gate():
    report = complete_report()
    assert report["status"] == "PASS"
    assert report["pair_count"] == 4
    assert report["required_count"] == 6
    assert report["passed_count"] == 6
    assert report["coverage_percent"] == 100


def test_report_preserves_every_reviewed_exclusion_separately_from_passes():
    report = complete_report()
    assert report["excluded_count"] == 2
    assert report["passed_count"] + report["excluded_count"] == 8
    assert sorted(report["exclusions"], key=lambda item: item["scope"]) == [
        {
            "scope": f"freddie-sample-{rule}-invalid",
            "rationale": f"Reviewed fixture exception for {rule}",
            "approver": "qa-reviewer", "approval_date": "2026-10-01",
        }
        for rule in ("area-maximum", "area-minimum")
    ]
