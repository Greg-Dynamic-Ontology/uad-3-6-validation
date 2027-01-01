"""IT-100R19S1: offline review of a completed three-phase regression.

Under ADR 0029, regression is an independent prerequisite for production
promotion, not a substitute for hosted QA coverage or release authorization.

The real batch files invoke regression_phase_runner.py. Review its saved
artifacts from an isolated synthetic candidate; never execute the batch
files, collect tests, invoke pytest recursively, or contact QA/WorkOS.

Construct version-3 Turtle and logs independently of the runner's writer.
The fixture records Windows unattended, native Linux and Windows interactive
phases, their source fingerprint, chronology, platforms, exact test execution
and log digests. The association with the actual frozen Git commit/tree and
hosted build belongs to the production release review (IT-100R19S4).
"""
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import subprocess

import pytest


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


def _phase_log(root, number, selected, candidate_hash):
    other_count = len(ELIGIBLE) - len(selected)
    start, finish = TIMES[number]
    lines = [
        "============================= test session starts =============================",
        "collecting ... ",
        f"Run {RUN_ID}: {len(ELIGIBLE)} eligible tests",
        f"Phase 1: {len(PHASE_1)}; Phase 2: {len(PHASE_2)}; Phase 3: {len(PHASE_3)}; "
        "overlap: 0; omitted eligible tests: 0",
        f"Existing policy exclusions: {len(POLICY_EXCLUDED)} (listed in regression-partition.ttl)",
        f"Executing Phase {number}: {len(selected)}; deferred to other phase: {other_count}",
        f"Candidate SHA-256: {candidate_hash}",
        f"Execution platform: {PLATFORMS[number]}",
        f"Phase {number} started at: {start}",
        "",
    ]
    for node_id in selected:
        if number == 3 and node_id in (PHASE_3[0], PHASE_3[2], PHASE_3[-1]):
            # The real interactive phase writes the node ID, prompts, then
            # PASSED on its own line; preserve that evidence shape.
            lines.extend([node_id + " ", "Synthetic completed interaction.", "PASSED"])
        else:
            lines.append(node_id + " PASSED")
    lines.append(f"Phase {number} finished all selected tests: True; pytest exit code: 0")
    if number == 3:
        lines.extend([
            "Combined execution covers every eligible test exactly once: True",
            "Phase 1 exit code: 0; Phase 2 exit code: 0; Phase 3 exit code: 0",
        ])
    # Linux collects only its native node IDs. Windows collects the full
    # inventory and deselects policy exclusions plus the other phases.
    deselected = 0 if number == 2 else other_count + len(POLICY_EXCLUDED)
    lines.append(
        f"================ {len(selected)} passed, "
        f"{deselected} deselected in 1.00s ================"
    )
    lines.append(f"Phase {number} finished at: {finish}")
    if number == 3:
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


def test_verify_pre_commit_evidence_outside_the_running_test_suite(tmp_path, monkeypatch):
    # Given the focused IT-100 cases have passed, the reviewer reads saved
    # evidence for the same candidate; this fixture is not a real regression.
    candidate = tmp_path / "candidate"
    candidate_hash = _write_green_evidence(candidate)
    before = _snapshot(candidate)

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "IT-100R19S1: reviewing saved regression evidence must not run tests "
            "recursively, launch batch files, or execute another process."
        )

    monkeypatch.setattr(pytest, "main", forbidden)
    monkeypatch.setattr(pytest, "console_main", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    # Import the actual project runner, not the inert synthetic fixture.
    runner = importlib.import_module("regression_phase_runner")
    verify = getattr(runner, "verify_precommit_evidence", None)
    assert callable(verify), (
        "IT-100R19S1: provide an offline verify_precommit_evidence(project_root=...) "
        "operation that checks all three phase logs and the RDF partition."
    )
    report = verify(project_root=candidate)

    assert report["status"] == "GREEN", report
    assert report["accepted"] is True, report
    assert report["errors"] == [], report
    assert report["run_id"] == RUN_ID
    assert report["candidate_sha256"] == candidate_hash
    assert report["phase1_completed_before_phase2"] is True
    assert report["phase2_completed_before_phase3"] is True
    assert report["phase_exit_codes"] == {1: 0, 2: 0, 3: 0}
    assert report["combined_exit_code"] == 0
    assert report["eligible_test_count"] == len(ELIGIBLE)
    assert report["started_test_count"] == len(ELIGIBLE)
    assert report["finished_test_count"] == len(ELIGIBLE)
    assert report["verified_required_workflows"] == {
        "authorized_customer_validation": True,
        "billing": True,
        "access_denial": True,
        "sign_out": True,
        "native_linux_core_protection": True,
    }
    assert _snapshot(candidate) == before, (
        "The offline evidence reviewer must not rewrite, discard or regenerate artifacts."
    )
