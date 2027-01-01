"""IT-100R17S1: expose manifest coverage and its supporting evidence.

Exercise the existing coverage-report service with one reviewed manifest,
source baselines in the established IT-100R3S1 format, and normalized QA
execution evidence in the IT-100R7/R9 format. The report is a read-only
view of these inputs; no deployment, live database, or UI is required.

Separate the number of planned tests from the number of submissions.
Synthetic contexts and approved exclusions are not original-source passes.
"""
from copy import deepcopy
from hashlib import sha256
from itertools import product

from app.services import gse_constraint_sources as sources


BUILD = "it100-r17s1-candidate"
REVISION = sha256(b"reviewed synthetic IT-100R17S1 manifest").hexdigest()
FANNIE = "fannie-mae-sample"
FREDDIE = "freddie-mac-sample"
AREA_MIN = "area-minimum"
AREA_MAX = "area-maximum"
GARAGE = "garage-area"
AREA_1 = "/MESSAGE/PROPERTY[1]/AREA"
AREA_2 = "/MESSAGE/PROPERTY[2]/AREA"
SYNTHETIC_PATH = "/MESSAGE/PROPERTY[2]/GARAGE/AREA"


def _finding(rule, path):
    return {
        "constraint_key": rule,
        "message_id": "M1",
        "severity": "Fatal",
        "path": path,
    }


def _reviewed_inputs():
    # Distinct source identities retain their own baselines, even when their
    # underlying source XML is byte-identical.
    baselines = {
        FANNIE: {
            "build": BUILD,
            "status": "READY",
            "findings": [{
                "finding_id": "unrelated-original-finding",
                "severity": "Warning",
                "data_location": "/MESSAGE/PROPERTY[1]/OTHER",
                "count": 2,
            }],
        },
        FREDDIE: {"build": BUILD, "status": "READY", "findings": []},
    }
    # The baselines above represent already captured source-specific evidence,
    # not findings derived by the reporting service.
    rule_keys = [AREA_MIN, AREA_MAX, GARAGE]
    source_ids = [FANNIE, FREDDIE]
    source_digest = sha256(b"identical synthetic agency XML").hexdigest()
    matrix, cases, executions = [], [], []

    def pair(rule, source, status, occurrences, reason=None):
        row = {
            "constraint_key": rule, "source_id": source,
            "status": status, "occurrences": occurrences,
            "baseline": deepcopy(baselines[source]),
            "source_digest": source_digest,
        }
        if reason is not None:
            row["reason"] = reason
        matrix.append(row)

    pair(AREA_MIN, FANNIE, "APPLICABLE", [AREA_1, AREA_2])
    pair(AREA_MAX, FANNIE, "APPLICABLE", [AREA_1])
    pair(GARAGE, FANNIE, "NOT APPLICABLE", [],
         "Reviewed original has no applicable garage context.")
    pair(AREA_MIN, FREDDIE, "APPLICABLE", [AREA_1])
    pair(AREA_MAX, FREDDIE, "APPLICABLE", [AREA_1])
    pair(GARAGE, FREDDIE, "BLOCKED", [],
         "Original applicability remains unresolved.")

    def case(case_id, rule, source, path, variant, status="READY",
             expected=None, reason=None, synthetic=False):
        occurrence = sha256("\0".join((source, rule, path)).encode()).hexdigest()
        item = {
            "case_id": case_id, "constraint_key": rule, "source_id": source,
            "occurrence_key": occurrence, "path": path, "variant": variant,
            "status": status, "source_digest": source_digest,
        }
        if expected is not None:
            item["expected_findings"] = expected
        if reason is not None:
            item["reason"] = reason
        if synthetic:
            item.update(synthetic=True, prerequisite_edits=[{
                "path": "/MESSAGE/PROPERTY[2]/GARAGE",
                "before": None, "after": None,
            }])
        cases.append(item)
        return item

    def execution(item, submission, outcome, actual):
        executions.append({
            "case_id": item["case_id"],
            "run_id": "hosted-campaign",
            "submission_id": submission,
            "build": BUILD,
            "specification_digest": REVISION,
            "outcome": outcome,
            "expected_findings": deepcopy(item["expected_findings"]),
            "observed_findings": actual,
        })

    positive = case("minimum-valid", AREA_MIN, FANNIE, AREA_1,
                    "exactly the minimum", expected=[])
    execution(positive, "submission-valid-1", "PASS", [])
    # A successful retry is another trace, not another planned test.
    execution(positive, "submission-valid-2", "PASS", [])

    negative = case("minimum-invalid", AREA_MIN, FANNIE, AREA_2,
                    "one permitted step below",
                    expected=[_finding(AREA_MIN, AREA_2)])
    execution(negative, "submission-invalid", "PASS",
              deepcopy(negative["expected_findings"]))
    case("reviewed-exclusion", AREA_MIN, FANNIE, AREA_2,
         "exactly the minimum", expected=[])

    mismatch = case("maximum-mismatch", AREA_MAX, FANNIE, AREA_1,
                    "one permitted step above",
                    expected=[_finding(AREA_MAX, AREA_1)])
    wrong_finding = dict(mismatch["expected_findings"][0], message_id="M2")
    execution(mismatch, "submission-mismatch", "FAIL", [wrong_finding])

    case("blocked-expectation", AREA_MIN, FREDDIE, AREA_1,
         "one permitted step below", status="BLOCKED",
         reason="Reviewed step has not been resolved.")
    case("pending", AREA_MIN, FREDDIE, AREA_1,
         "exactly the minimum", expected=[])
    case("unsupported-generator", AREA_MAX, FREDDIE, AREA_1,
         "one permitted step above", status="NOT IMPLEMENTED",
         reason="No supported generator for this reviewed variant.")

    synthetic = case("synthetic-present", GARAGE, FREDDIE, SYNTHETIC_PATH,
                     "present", expected=[], synthetic=True)
    execution(synthetic, "submission-synthetic", "PASS", [])
    case("synthetic-missing", GARAGE, FREDDIE, SYNTHETIC_PATH,
         "missing", expected=[_finding(GARAGE, SYNTHETIC_PATH)],
         synthetic=True)

    exclusions = [{
        "scope": "reviewed-exclusion",
        "rationale": "Reviewer approved this fixture-specific exception.",
        "approver": "qa-reviewer",
        "approval_date": "2026-12-30",
    }]
    return {
        "constraint_keys": rule_keys,
        "source_ids": source_ids,
        "matrix": matrix,
        "cases": cases,
        "executions": executions,
        "exclusions": exclusions,
        "build": BUILD,
        "specification_digest": REVISION,
    }


def test_drill_down_from_agency_coverage_to_evidence():
    inputs = _reviewed_inputs()
    original = deepcopy(inputs)
    report = sources.evaluate_coverage_gate(**inputs)
    assert inputs == original, "Opening a report must not change reviewed evidence."
    assert report["status"] == "BLOCKED", "Incomplete or failed evidence cannot approve deployment."
    assert report["pair_count"] == 6

    # RED: the existing approval summary is not yet a drill-down report.
    assert "matrix" in report, (
        "IT-100R17S1: the coverage report must expose the constraint-by-source "
        "matrix, including its linked occurrence, variant and finding evidence."
    )
    rows = {(row["constraint_key"], row["source_id"]): row for row in report["matrix"]}
    assert len(report["matrix"]) == len(rows) == 6
    assert set(rows) == set(product(inputs["constraint_keys"], inputs["source_ids"]))

    expected_pair_status = {
        (AREA_MIN, FANNIE): "PASS",
        (AREA_MAX, FANNIE): "FAIL",
        (GARAGE, FANNIE): "NOT APPLICABLE",
        (AREA_MIN, FREDDIE): "BLOCKED",
        (AREA_MAX, FREDDIE): "NOT IMPLEMENTED",
        (GARAGE, FREDDIE): "BLOCKED",
    }
    assert {key: row["status"] for key, row in rows.items()} == expected_pair_status

    # Starting from each pair, a reviewer can follow the original paths,
    # source baseline and every original-context variant. Identical source
    # digests do not merge two agency identities.
    variants = {}
    for planned in original["matrix"]:
        key = (planned["constraint_key"], planned["source_id"])
        row = rows[key]
        assert row["baseline"] == planned["baseline"]
        assert row["source_digest"] == planned["source_digest"]
        assert row["occurrences"] == planned["occurrences"]
        if "reason" in planned:
            assert row["reason"] == planned["reason"]
        expected_ids = {
            item["case_id"] for item in original["cases"]
            if (item["constraint_key"], item["source_id"]) == key
            and not item.get("synthetic", False)
        }
        assert {item["case_id"] for item in row["cases"]} == expected_ids
        assert len(row["cases"]) == len(expected_ids), "Retry produced a duplicate planned case."
        for item in row["cases"]:
            assert item["case_id"] not in variants
            variants[item["case_id"]] = item

    # Actual findings stay attached to the execution that produced them.
    # Preserve multiple traces for review without counting them as more cases.
    synthetic_cases = report["synthetic_cases"]
    assert len(synthetic_cases) == 2
    assert {item["case_id"] for item in synthetic_cases} == {
        "synthetic-present", "synthetic-missing",
    }
    for item in synthetic_cases:
        assert item["synthetic"] is True
        assert item["case_id"] not in variants
        variants[item["case_id"]] = item
    assert set(variants) == {case["case_id"] for case in original["cases"]}

    outcomes = {
        "minimum-valid": "PASS",
        "minimum-invalid": "PASS",
        "reviewed-exclusion": "EXCLUDED",
        "maximum-mismatch": "FAIL",
        "blocked-expectation": "BLOCKED",
        "pending": "PENDING",
        "unsupported-generator": "NOT IMPLEMENTED",
        "synthetic-present": "PASS",
        "synthetic-missing": "PENDING",
    }
    assert {key: item["outcome"] for key, item in variants.items()} == outcomes
    for planned in original["cases"]:
        item = variants[planned["case_id"]]
        for field in ("constraint_key", "source_id", "occurrence_key", "path", "variant"):
            assert item[field] == planned[field]
        assert item.get("expected_findings") == planned.get("expected_findings")
        if "reason" in planned:
            assert item["reason"] == planned["reason"]
        if planned.get("synthetic"):
            assert item["prerequisite_edits"] == planned["prerequisite_edits"]
        evidence = [
            execution for execution in original["executions"]
            if execution["case_id"] == planned["case_id"]
        ]
        actual = item["executions"]
        assert len(actual) == len(evidence)
        by_submission = {execution["submission_id"]: execution for execution in actual}
        assert set(by_submission) == {execution["submission_id"] for execution in evidence}
        for execution in evidence:
            retained = by_submission[execution["submission_id"]]
            for field in ("run_id", "build", "specification_digest", "outcome",
                          "expected_findings", "observed_findings"):
                assert retained[field] == execution[field]

    assert report["exclusions"] == original["exclusions"]
    assert report["pair_counts"] == {
        "PASS": 1, "FAIL": 1, "NOT APPLICABLE": 1,
        "BLOCKED": 2, "NOT IMPLEMENTED": 1,
    }
    # Case counts describe only original-context cases. Pending and approved
    # exclusions are distinct categories; a synthetic pass is not an
    # original-source pass, and synthetic paths do not inflate occurrences.
    assert {key: count for key, count in report["case_counts"].items() if count} == {
        "PASS": 2, "FAIL": 1, "BLOCKED": 1, "NOT IMPLEMENTED": 1,
        "PENDING": 1, "EXCLUDED": 1,
    }
    assert report["original_occurrence_count"] == 5
    assert report["manifest_case_count"] == len(original["cases"]) == 9
    assert sum(report["case_counts"].values()) + len(synthetic_cases) == len(original["cases"])
