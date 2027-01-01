"""IT-100R19S2: reject incomplete three-phase regression evidence.

The baseline uses independent version-3 Turtle and sealed logs for the
same synthetic candidate as R19S1. Each example damages exactly the
intended evidence dimension. All files belong to tmp_path. No real
regression, hosted campaign or Git command is executed.

Preserve both independent gates and archival of rejected evidence.
The legacy review field commit_allowed expresses the conjunction of the
two evidence gates; it is not permission to commit or deploy.
"""
from hashlib import sha256
import json
import os
import subprocess

import pytest

import regression_phase_runner as runner
from app.services.gse_constraint_sources import evaluate_coverage_gate


RUN_ID = "71a10019100000000000000000000001"
RUN_IRI = f"urn:uad:regression:run:{RUN_ID}"
REG = "https://dynamicontology.com/uad36/regression#"
IS_8_R3_S1 = (
    "tests/information-security-tests/"
    "test_is_8_r3_s1_do_not_write_process_memory_to_disk_when_uad_crashes.py"
)
PHASE_1 = (
    "tests/test_it_100_r18_s3_protect_remote_controls.py::test_protect_remote_controls[pause]",
    "tests/test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once.py::"
    "test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once[chromium-100-credits]",
    "tests/test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once.py::"
    "test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once[chromium-500-credits]",
    "tests/test_customer_account_billing_authorization.py::"
    "test_it_16_r1_s3_allows_billing_activity_only_within_member_account[purchase-validation-credits]",
    IS_8_R3_S1 + "::test_is_8_r3_s1_shared_startup_disables_core_files[staging]",
    IS_8_R3_S1 + "::test_is_8_r3_s1_shared_startup_disables_core_files[production]",
)
PHASE_2 = (
    IS_8_R3_S1 + "::test_is_8_r3_s1_native_linux_core_limit[staging]",
    IS_8_R3_S1 + "::test_is_8_r3_s1_native_linux_core_limit[production]",
)
PHASE_3 = (
    "tests/test_it_66_r1_s1_reach_account_validation_after_sign_in.py::"
    "test_it_66_r1_s1_reach_account_validation_after_sign_in",
    "tests/test_it_66_r2_s2_close_new_cycle_on_first_passing_result.py::"
    "test_it_66_r2_s2_closes_new_cycle_on_first_passing_result[chromium]",
    "tests/test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result.py::"
    "test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result",
    "tests/test_it_66_r1_s4_reject_cycle_request_without_account_authorization.py::"
    "test_it_66_r1_s4_reject_cycle_request_without_account_authorization",
    "tests/test_it_75_r2_s1_sign_out_from_customer_account_page.py::"
    "test_it_75_r2_s1_sign_out_from_customer_account_page",
)
POLICY_EXCLUDED = (
    "tests/test_logical_schema_graph_is_generated.py::"
    "test_complete_uad_graph_matches_canonical_artifact",
    "tests/test_namespace_correction_complete_graph.py::"
    "test_complete_logical_schema_graph_is_namespace_corrected",
)
PHASES = {1: PHASE_1, 2: PHASE_2, 3: PHASE_3}
PLATFORMS = {1: "win32", 2: "linux", 3: "win32"}
ELIGIBLE = PHASE_1 + PHASE_2 + PHASE_3
TIMES = {
    1: ("2026-12-30T15:00:00Z", "2026-12-30T15:15:00Z"),
    2: ("2026-12-30T15:18:00Z", "2026-12-30T15:25:00Z"),
    3: ("2026-12-30T15:28:00Z", "2026-12-30T15:35:00Z"),
}


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _quoted(value):
    return json.dumps(value, ensure_ascii=False)


def _test_iri(node_id):
    # Match the existing runner's stable node-ID IRIs.
    return "<urn:uad:regression:test:" + sha256(node_id.encode("utf-8")).hexdigest() + ">"


def _test_list(node_ids):
    return "( " + " ".join(_test_iri(node_id) for node_id in node_ids) + " )"


def _candidate(root):
    # Only synthetic, test-owned sources: no user project files or credentials.
    # Application and regression sources are both in the candidate fingerprint.
    files = {
        "app/main.py": "# synthetic application candidate\n",
        "app/services/validation.py": "# synthetic validation implementation\n",
        "config/configuration.ttl": "@prefix test: <urn:synthetic:> .\n",
        "pyproject.toml": "[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
        "regression_phase_runner.py": "# synthetic evidence producer\n",
        "run-regression-phase-1.bat": "@echo off\r\npython regression_phase_runner.py 1\r\n",
        "run-regression-phase-2.bat": "@echo off\r\npython regression_phase_runner.py 2\r\n",
        "run-regression-phase-3.bat": "@echo off\r\npython regression_phase_runner.py 3\r\n",
    }
    for node_id in ELIGIBLE + POLICY_EXCLUDED:
        path = node_id.split("::", 1)[0]
        files.setdefault(path, f"# synthetic candidate source: {path}\n")
    fingerprints = {
        name: _digest(_write(root / name, content))
        for name, content in sorted(files.items())
    }
    # Canonical digest of the relative-path -> content SHA-256 mapping.
    candidate_hash = sha256(
        json.dumps(fingerprints, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return fingerprints, candidate_hash


def _phase_log(root, number, selected, candidate_hash, *, phases=PHASES):
    eligible_count = sum(len(nodes) for nodes in phases.values())
    other_count = eligible_count - len(selected)
    last_phase = max(phases)
    start, finish = TIMES[number]
    lines = [
        "============================= test session starts =============================",
        "collecting ... ",
        f"Run {RUN_ID}: {eligible_count} eligible tests",
        "; ".join(f"Phase {n}: {len(nodes)}" for n, nodes in phases.items())
        + "; overlap: 0; omitted eligible tests: 0",
        f"Existing policy exclusions: {len(POLICY_EXCLUDED)} (listed in regression-partition.ttl)",
        f"Executing Phase {number}: {len(selected)}; deferred to other phase: {other_count}",
        f"Candidate SHA-256: {candidate_hash}",
        *([f"Execution platform: {PLATFORMS[number]}"] if last_phase == 3 else []),
        f"Phase {number} started at: {start}",
        "",
    ]
    for node_id in selected:
        if number == last_phase and node_id in (PHASE_3[0], PHASE_3[2], PHASE_3[-1]):
            # The real interactive phase writes the node ID, prompts, then
            # PASSED on its own line; preserve that evidence shape.
            lines.extend([node_id + " ", "Synthetic completed interaction.", "PASSED"])
        else:
            lines.append(node_id + " PASSED")
    lines.append(f"Phase {number} finished all selected tests: True; pytest exit code: 0")
    if number == last_phase:
        lines.extend([
            "Combined execution covers every eligible test exactly once: True",
            "; ".join(f"Phase {n} exit code: 0" for n in phases),
        ])
    # Linux collects only its native node IDs. Windows collects the full
    # inventory and deselects policy exclusions plus the other phases.
    deselected = 0 if last_phase == 3 and number == 2 else other_count + len(POLICY_EXCLUDED)
    lines.append(
        f"================ {len(selected)} passed, "
        f"{deselected} deselected in 1.00s ================"
    )
    lines.append(f"Phase {number} finished at: {finish}")
    if number == last_phase:
        lines.append("Combined regression exit code: 0")
    return _write(root / f"regression-phase-{number}.log", "\n".join(lines) + "\n")


def _write_green_evidence(root):
    fingerprints, candidate_hash = _candidate(root)
    logs = {
        n: _phase_log(root, n, selected, candidate_hash)
        for n, selected in PHASES.items()
    }
    sources = ",\n        ".join(
        "[ a reg:SourceFingerprint ; "
        f"reg:relativePath {_quoted(name)} ; reg:sha256 {_quoted(digest)} ]"
        for name, digest in fingerprints.items()
    )
    ttl = [
        "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
        f"@prefix reg: <{REG}> .",
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
        "",
        f"<{RUN_IRI}> a reg:RegressionRun ;",
        f"    reg:eligibleTests {_test_list(ELIGIBLE)} ;",
        "    reg:formatVersion 3 ;",
        f"    reg:phase <{RUN_IRI}:phase:1>, <{RUN_IRI}:phase:2>, <{RUN_IRI}:phase:3> ;",
        f"    reg:policyExcludedTests {_test_list(POLICY_EXCLUDED)} ;",
        f"    reg:runId {_quoted(RUN_ID)} ;",
        f"    reg:candidateSha256 {_quoted(candidate_hash)} ;",
        "    reg:combinedExitCode 0 ;",
        f"    reg:sourceFingerprint {sources} .",
        "",
    ]
    for number, selected in PHASES.items():
        start, finish = TIMES[number]
        ttl.extend([
            f"<{RUN_IRI}:phase:{number}> a reg:RegressionPhase ;",
            f"    reg:phaseNumber {number} ;",
            "    reg:result [ a reg:PhaseResult ;",
            "        reg:complete true ;",
            "        reg:exitCode 0 ;",
            '        reg:status "sealed" ;',
            f"        reg:executionPlatform {_quoted(PLATFORMS[number])} ;",
            f"        reg:candidateSha256 {_quoted(candidate_hash)} ;",
            f"        reg:startedAt {_quoted(start)}^^xsd:dateTime ;",
            f"        reg:finishedAt {_quoted(finish)}^^xsd:dateTime ;",
            f"        reg:logSha256 {_quoted(_digest(logs[number]))} ;",
            f"        reg:startedTests {_test_list(selected)} ;",
            f"        reg:finishedTests {_test_list(selected)} ;",
            "        reg:outcomeSummary [ a reg:OutcomeSummary ;",
            f"            reg:outcome [ reg:count {len(selected)} ; reg:label \"call:passed\" ] ] ] ;",
            f"    reg:selectedTests {_test_list(selected)} .",
            "",
        ])
    for node_id in ELIGIBLE + POLICY_EXCLUDED:
        ttl.extend([
            f"{_test_iri(node_id)} a reg:TestCase ;",
            f"    reg:nodeId {_quoted(node_id)} .",
            "",
        ])
    _write(root / "regression-partition.ttl", "\n".join(ttl))
    return candidate_hash


def _snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*") if path.is_file()
    }


ARTIFACTS = (
    "regression-partition.ttl",
    "regression-phase-1.log",
    "regression-phase-2.log",
    "regression-phase-3.log",
)


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    root = tmp_path / "candidate"
    candidate_hash = _write_green_evidence(root)
    monkeypatch.setattr(runner, "ROOT", root)
    monkeypatch.setattr(runner, "MANIFEST", root / ARTIFACTS[0])

    def forbidden(*args, **kwargs):
        pytest.fail("Evidence review and restart preparation must not execute tests or commands.")

    monkeypatch.setattr(pytest, "main", forbidden)
    monkeypatch.setattr(pytest, "console_main", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    baseline = runner.verify_precommit_evidence(project_root=root)
    assert baseline["accepted"] is True, ("SETUP: sealed regression must pass", baseline)
    assert baseline["status"] == "GREEN", baseline
    assert baseline["errors"] == [], baseline
    assert baseline["candidate_sha256"] == candidate_hash, baseline
    assert baseline["phase_exit_codes"] == {1: 0, 2: 0, 3: 0}, baseline
    return root, candidate_hash


def _hosted_evidence(build, *, complete=True):
    """One synthetic applicable case, evaluated by the established coverage gate."""
    rule, source, path = "synthetic-rule", "synthetic-agency-file", "/REPORT/VALUE"
    specification = sha256(b"synthetic specification").hexdigest()
    occurrence = sha256(path.encode()).hexdigest()
    case = {
        "case_id": "synthetic-case",
        "constraint_key": rule,
        "source_id": source,
        "occurrence_key": occurrence,
        "path": path,
        "variant": "exactly minimum",
        "status": "READY",
        "expected_findings": [],
    }
    execution = {
        "case_id": case["case_id"],
        "run_id": "synthetic-hosted-run",
        "submission_id": "synthetic-submission",
        "build": build,
        "specification_digest": specification,
        "outcome": "PASS",
        "expected_findings": [],
        "observed_findings": [],
    }
    return {
        "constraint_keys": [rule],
        "source_ids": [source],
        "matrix": [{
            "constraint_key": rule,
            "source_id": source,
            "status": "APPLICABLE",
            "occurrences": [path],
        }],
        "cases": [case],
        "executions": [execution] if complete else [],
        "exclusions": [],
        "build": build,
        "specification_digest": specification,
    }


# Each example of the revised R19S2 outline has a defect-specific diagnostic.
# The original five defect IDs are retained; the old interactive missing-log
# and mismatched-run cases now refer to Phase 3.
DEFECTS = {
    "missing-manifest": "Missing or invalid Turtle manifest",
    "missing-phase1-log": "Phase 1 log is missing or unreadable",
    "missing-phase2-log": "Phase 2 log is missing or unreadable",
    "missing-log": "Phase 3 log is missing or unreadable",
    "mismatched-run": "Phase 3 log evidence: Run",
    "changed-candidate": "Current candidate sources differ",
    "altered-sealed-log": "Phase 2 log does not match its sealed digest",
    "missing-execution": "Completed phase lacks exact execution evidence",
    "duplicate-execution": "Completed phase lacks exact execution evidence",
    "wrong-phase": "Only the native Linux cases must run in Phase 2",
    "overlapping-phases": "Phase 1 must finish before Phase 2 starts",
    "failed-phase": "All phase exits and the combined exit must be recorded as zero",
    "nonzero-combined-exit": "All phase exits and the combined exit must be recorded as zero",
    "skipped-required": "Required billing workflow evidence is missing or nonpassing",
    "skipped-linux": "Every selected Phase 2 case must pass",
    "skipped-interactive": "Every selected Phase 3 case must pass",
    "wrong-linux-platform": "Phase 2 has an invalid execution platform",
    "deferred-phase3": "Phase 3 has no complete, successful exact execution",
    "historical-two-phase": "Two-phase evidence cannot approve a three-phase candidate",
}


def _replace_log(root, document, number, old, new):
    """Change a log fact and reseal it, so unrelated hash errors cannot mask it."""
    path = root / f"regression-phase-{number}.log"
    contents = path.read_text(encoding="utf-8")
    assert old in contents, ("SETUP: expected original log fact", old)
    _write(path, contents.replace(old, new, 1))
    document["results"][str(number)]["log_sha256"] = _digest(path)


def _damage_regression(root, defect):
    """Introduce one test-owned evidence defect without running any tests."""
    missing = {
        "missing-manifest": ARTIFACTS[0],
        "missing-phase1-log": ARTIFACTS[1],
        "missing-phase2-log": ARTIFACTS[2],
        "missing-log": ARTIFACTS[3],
    }
    if defect in missing:
        (root / missing[defect]).unlink()
        return
    if defect == "changed-candidate":
        source = root / "app/services/validation.py"
        _write(source, source.read_text(encoding="utf-8") + "# changed candidate\n")
        return
    if defect == "altered-sealed-log":
        # Deliberately do not reseal the altered bytes.
        log = root / ARTIFACTS[2]
        log.write_bytes(log.read_bytes() + b"Altered after sealing.\n")
        return

    document = runner.load_manifest(root / ARTIFACTS[0])
    results = document["results"]
    first, second, third = (results[str(n)] for n in (1, 2, 3))

    if defect == "duplicate-execution":
        first["started"].append(PHASE_1[0])
        first["finished"].append(PHASE_1[0])
    elif defect == "missing-execution":
        first["started"].remove(PHASE_1[0])
        first["finished"].remove(PHASE_1[0])
    elif defect == "mismatched-run":
        _replace_log(root, document, 3, f"Run {RUN_ID}:",
                     "Run unrelated-regression-run:")
    elif defect == "wrong-phase":
        # Exchange one unattended and one native case. Keep the overall
        # inventory, exact executions, counts and digests internally consistent.
        phases = {
            1: (PHASE_2[0],) + PHASE_1[1:],
            2: (PHASE_1[0],) + PHASE_2[1:],
            3: PHASE_3,
        }
        for number in (1, 2):
            nodes = phases[number]
            document["plan"][f"phase{number}"] = list(nodes)
            result = results[str(number)]
            result["started"] = list(nodes)
            result["finished"] = list(nodes)
            log = _phase_log(root, number, nodes, document["candidate_sha256"],
                             phases=phases)
            result["log_sha256"] = _digest(log)
    elif defect == "overlapping-phases":
        overlapping_start = "2026-12-30T15:14:00Z"
        _replace_log(root, document, 2, f"Phase 2 started at: {second['started_at']}",
                     f"Phase 2 started at: {overlapping_start}")
        second["started_at"] = overlapping_start
    elif defect == "wrong-linux-platform":
        _replace_log(root, document, 2, "Execution platform: linux",
                     "Execution platform: win32")
        second["execution_platform"] = "win32"
    elif defect == "deferred-phase3":
        del results["3"]
        del document["combined_exit_code"]
        (root / ARTIFACTS[3]).unlink()
    elif defect == "nonzero-combined-exit":
        document["combined_exit_code"] = 1
        _replace_log(root, document, 3, "Combined regression exit code: 0",
                     "Combined regression exit code: 1")
    elif defect == "historical-two-phase":
        # Produce a structurally valid version-2 manifest and its corresponding
        # logs, while keeping the current three-phase candidate fingerprint.
        # Even a complete historical record cannot approve this candidate.
        phases = {1: PHASE_1, 2: PHASE_3}
        document["format_version"] = 2
        plan = document["plan"]
        plan["eligible"] = list(PHASE_1 + PHASE_3)
        plan["phase2"] = list(PHASE_3)
        del plan["phase3"]
        results["2"] = third
        del results["3"]
        for number, nodes in phases.items():
            result = results[str(number)]
            result.pop("execution_platform")
            result["started_at"], result["finished_at"] = TIMES[number]
            log = _phase_log(root, number, nodes, document["candidate_sha256"],
                             phases=phases)
            result["log_sha256"] = _digest(log)
        (root / ARTIFACTS[3]).unlink()
    elif defect in ("skipped-required", "skipped-linux", "skipped-interactive", "failed-phase"):
        number, selected, node_id = {
            "skipped-required": (1, PHASE_1, PHASE_1[1]),
            "skipped-linux": (2, PHASE_2, PHASE_2[0]),
            "skipped-interactive": (3, PHASE_3, PHASE_3[1]),
            "failed-phase": (1, PHASE_1, PHASE_1[1]),
        }[defect]
        skipped = defect != "failed-phase"
        verdict = "SKIPPED (synthetic required case)" if skipped else "FAILED"
        _replace_log(root, document, number, node_id + " PASSED", node_id + " " + verdict)
        _replace_log(root, document, number, f"{len(selected)} passed,",
                     f"{len(selected) - 1} passed, 1 {'skipped' if skipped else 'failed'},")
        results[str(number)]["outcomes"] = {
            "call:passed": len(selected) - 1,
            ("setup:skipped" if skipped else "call:failed"): 1,
        }
        if not skipped:
            _replace_log(root, document, number, "pytest exit code: 0", "pytest exit code: 1")
            results[str(number)]["exit_code"] = 1
            document["combined_exit_code"] = 1
            _replace_log(root, document, 3, "Phase 1 exit code: 0", "Phase 1 exit code: 1")
            _replace_log(root, document, 3, "Combined regression exit code: 0",
                         "Combined regression exit code: 1")
    else:
        raise AssertionError(f"Unknown evidence defect: {defect}")

    runner.save_manifest(document)


def _review(root, build, hosted_inputs):
    review = getattr(runner, "review_release_evidence", None)
    assert callable(review), (
        "IT-100R19S2: provide one release review operation requiring both "
        "accepted regression evidence and a passing hosted coverage gate."
    )
    return review(
        project_root=root,
        candidate_build=build,
        hosted_coverage_inputs=hosted_inputs,
    )


@pytest.mark.parametrize("defect", list(DEFECTS))
def test_passing_campaign_cannot_replace_rejected_regression(candidate, defect):
    root, candidate_hash = candidate
    _damage_regression(root, defect)
    before = _snapshot(root)
    regression = runner.verify_precommit_evidence(project_root=root)
    assert regression["status"] == "BLOCKED", regression
    assert regression["accepted"] is False, regression
    assert any(DEFECTS[defect] in error for error in regression["errors"]), regression
    assert _snapshot(root) == before, "Offline review must preserve rejected evidence."

    # The hosted gate genuinely passes for this synthetic candidate.
    hosted = _hosted_evidence(candidate_hash)
    assert evaluate_coverage_gate(**hosted)["status"] == "PASS"

    report = _review(root, candidate_hash, hosted)

    assert report["regression_status"] == "BLOCKED", report
    assert report["hosted_coverage_status"] == "PASS", report
    assert report["commit_allowed"] is False, report
    assert report["fresh_phase_1_required"] is True, report
    assert _snapshot(root) == before, "Review must preserve rejected evidence."


@pytest.mark.parametrize("hosted_complete", [False, True], ids=["incomplete", "passing"])
def test_green_regression_cannot_replace_hosted_coverage(candidate, hosted_complete):
    root, candidate_hash = candidate
    hosted = _hosted_evidence(candidate_hash, complete=hosted_complete)
    expected_status = "PASS" if hosted_complete else "BLOCKED"
    assert evaluate_coverage_gate(**hosted)["status"] == expected_status
    before = _snapshot(root)

    report = _review(root, candidate_hash, hosted)

    assert report["regression_status"] == "GREEN", report
    assert report["hosted_coverage_status"] == expected_status, report
    assert report["commit_allowed"] is hosted_complete, report
    assert report["fresh_phase_1_required"] is False, report
    assert _snapshot(root) == before, "Review must not modify evidence."


@pytest.mark.parametrize("defect", list(DEFECTS))
def test_fresh_phase_1_retains_rejected_evidence_before_replacement(candidate, defect):
    root, candidate_hash = candidate
    # Record the governed source paths before any manifest can be lost.
    source_paths = runner.load_manifest(root / ARTIFACTS[0])["plan"]["source_fingerprint"]
    _damage_regression(root, defect)
    assert runner.verify_precommit_evidence(project_root=root)["accepted"] is False
    current_fingerprints = {name: _digest(root / name) for name in source_paths}
    expected_candidate_hash = sha256(
        json.dumps(current_fingerprints, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if defect == "changed-candidate":
        assert expected_candidate_hash != candidate_hash
    else:
        assert expected_candidate_hash == candidate_hash
    originals = {
        name: (root / name).read_bytes()
        for name in ARTIFACTS if (root / name).is_file()
    }

    # This is the real runner's restart-preparation boundary, before main()
    # can open a log in write mode. No worker or live UI test is launched.
    new_run_id, new_candidate_hash = runner._prepare_phase(1)

    assert new_run_id and new_run_id != RUN_ID
    assert new_candidate_hash == expected_candidate_hash
    archive_root = root / "regression-evidence-archive"
    assert archive_root.is_dir(), (
        "IT-100R19S2: preserve the previous run's available evidence "
        "before returning from fresh Phase 1 preparation."
    )
    archived_runs = [entry for entry in archive_root.iterdir() if entry.is_dir()]
    assert len(archived_runs) == 1
    archive = archived_runs[0]
    for name in ARTIFACTS:
        if name in originals:
            assert (archive / name).read_bytes() == originals[name]
        else:
            assert not (archive / name).exists(), "Do not fabricate missing evidence."

    # Simulate replacement of active artifacts by a new run, using only
    # disposable fixture files. The previous evidence must survive.
    for name in originals:
        (root / name).write_bytes(b"synthetic replacement from fresh Phase 1")
        assert (archive / name).read_bytes() == originals[name]
