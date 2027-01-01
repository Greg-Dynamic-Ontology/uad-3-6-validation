"""Run the existing regression suite in three audited phases.

Phase 1: unattended regression. Phase 2: native Linux security cases (WSL
on Windows). Phase 3: interactive UI regression. Save beside pyproject.toml.
Each continuation requires the same candidate and sealed successful prior
phases. Existing conftest deselections remain in force.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from uuid import uuid4

from rdflib import BNode, Graph, Literal, Namespace, RDF, URIRef, XSD
from rdflib.collection import Collection


ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / "regression-partition.ttl"
REG = Namespace("https://dynamicontology.com/uad36/regression#")
INTERACTIVE_FILES = {
    "tests/test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result.py",
    "tests/test_it_66_r1_s1_reach_account_validation_after_sign_in.py",
    "tests/test_it_66_r1_s4_reject_cycle_request_without_account_authorization.py",
    "tests/test_it_66_r2_s2_close_new_cycle_on_first_passing_result.py",
    "tests/test_it_75_r2_s1_sign_out_from_customer_account_page.py",
}

LINUX_NATIVE_FILE = (
    "tests/information-security-tests/"
    "test_is_8_r3_s1_do_not_write_process_memory_to_disk_when_uad_crashes.py"
)
LINUX_NATIVE_FUNCTION = LINUX_NATIVE_FILE + "::test_is_8_r3_s1_native_linux_core_limit"
LINUX_REQUIRED_NODES = {
    LINUX_NATIVE_FUNCTION + "[staging]",
    LINUX_NATIVE_FUNCTION + "[production]",
}
WSL_DISTRO = "Ubuntu-26.04"
WSL_PYTHON = "/home/grego/.venvs/uad-3-6-validation/bin/python"


def _is_linux_native(nodeid):
    return nodeid == LINUX_NATIVE_FUNCTION or nodeid.startswith(
        LINUX_NATIVE_FUNCTION + "["
    )


def _phase_numbers(version):
    return (1, 2, 3) if version == 3 else (1, 2)


def _partition_line(plan):
    counts = "; ".join(f"Phase {n}: {len(plan[f'phase{n}'])}"
                       for n in (1, 2, 3) if f"phase{n}" in plan)
    return counts + "; overlap: 0; omitted eligible tests: 0"


def _requires_three_phases(root):
    return ((root / "run-regression-phase-3.bat").is_file()
            or (root / LINUX_NATIVE_FILE).is_file())


# Versions 2 and 3 fingerprint candidate sources, not generated regression evidence,
# mutable databases, caches, or secret files. These are the governed source and
# fixture locations; a new/removed file in this scope changes the fingerprint.
CANDIDATE_DIRECTORIES = (
    "app", "tests", "config", "features", "ontologies", "shacl-source",
    "site", "scripts", "utilities", "operators", "data", "artifacts/reference",
    "metadata", "generated", "templates", "static",
)
CANDIDATE_SUFFIXES = {
    ".py", ".ttl", ".trig", ".rdf", ".owl", ".nt", ".nq", ".rq", ".sparql",
    ".xml", ".xsd", ".csv", ".xlsx", ".json", ".yaml", ".yml", ".toml",
    ".html", ".css", ".js", ".sql", ".feature", ".bat", ".md", ".txt",
    ".png", ".ico", ".svg",
}
CANDIDATE_ROOT_FILES = (
    "pyproject.toml", "regression_phase_runner.py", "run-regression-phase-1.bat",
    "run-regression-phase-2.bat", "run-regression-phase-3.bat",
    "requirements.txt", "requirements-dev.txt",
    "uv.lock", "poetry.lock", "docs/methodology/otdd-development-flow.md",
)

VALIDATION_FILES = {
    "tests/test_it_66_r1_s1_reach_account_validation_after_sign_in.py",
    "tests/test_it_66_r2_s2_close_new_cycle_on_first_passing_result.py",
    "tests/test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result.py",
}
BILLING_FILES = {
    "tests/test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once.py",
    "tests/test_customer_account_billing_authorization.py",
}
ACCESS_FILES = {"tests/test_it_66_r1_s4_reject_cycle_request_without_account_authorization.py"}
SIGN_OUT_FILES = {"tests/test_it_75_r2_s1_sign_out_from_customer_account_page.py"}


def review_focused_coverage(*, inventory, outcomes, candidate_revision, results_revision, manual_evidence):
    """Compare required pytest node IDs (including parameters) with final outcomes.

    The caller supplies a separately collected inventory grouped by scenario.
    This review covers focused automation only. Manual notes never satisfy a case.
    """
    errors = []
    if not candidate_revision or not candidate_revision.strip() or results_revision != candidate_revision:
        errors.append("Missing or mismatched candidate revision.")
    if not inventory:
        errors.append("No required scenarios supplied.")

    blocking = {}
    for scenario, nodeids in inventory.items():
        if not scenario or not nodeids:
            errors.append(f"Missing scenario ID or required cases for {scenario!r}.")
            continue
        for nodeid in nodeids:
            status = outcomes.get(nodeid, "missing")
            if status != "passed":
                blocking.setdefault(scenario, {})[nodeid] = status

    return {
        "accepted": not errors and not blocking,
        "candidate_revision": candidate_revision,
        "results_revision": results_revision,
        "errors": errors,
        "blocking_cases": blocking,
        "automated_results": dict(outcomes),
        "manual_evidence": list(manual_evidence),
    }


def _candidate_path_allowed(relative):
    for part in relative.parts:
        lower = part.lower()
        if lower.startswith(".") or lower in {"__pycache__", "logs", "cache", "outputs"}:
            return False
        if lower.endswith((".pem", ".key")):
            return False
    # Never include a credential store or exported token/secret file.
    name = relative.name.lower()
    if relative.suffix.lower() != ".py" and any(
            word in name for word in ("credentials", "secrets", "private-key", "private_key")):
        return False
    return True


def source_fingerprint(project_root=None):
    root = Path(ROOT if project_root is None else project_root).resolve(strict=True)
    paths = {root / name for name in CANDIDATE_ROOT_FILES if (root / name).is_file()}
    for directory in CANDIDATE_DIRECTORIES:
        parent = root / directory
        if parent.is_symlink():
            raise ValueError("A candidate source directory is linked.")
        if parent.is_dir():
            for folder, dirs, files in os.walk(parent, followlinks=False):
                folder = Path(folder)
                dirs[:] = [name for name in dirs if _candidate_path_allowed(
                    (folder / name).relative_to(root))]
                for name in dirs:
                    child = folder / name
                    if child.is_symlink() or child.resolve() != child:
                        raise ValueError("A candidate source directory is linked.")
                for name in files:
                    path = folder / name
                    if (path.suffix.lower() in CANDIDATE_SUFFIXES
                            and _candidate_path_allowed(path.relative_to(root))):
                        paths.add(path)
    fingerprints = {}
    for path in sorted(paths):
        relative = path.relative_to(root)
        if not _candidate_path_allowed(relative):
            continue
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("A candidate source file is linked.")
        with path.open("rb") as stream:
            fingerprints[relative.as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return fingerprints


def _candidate_digest(fingerprints):
    canonical = json.dumps(fingerprints, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _utc_text(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("A timezone-aware regression timestamp is required.")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _now():
    return _utc_text(datetime.now(timezone.utc))


def save_manifest(document):
    """Persist queryable RDF relationships, never JSON embedded in literals."""
    graph = Graph()
    graph.bind("reg", REG)
    graph.bind("xsd", XSD)
    run = URIRef("urn:uad:regression:run:" + document["run_id"])
    graph.add((run, RDF.type, REG.RegressionRun))
    version = document.get("format_version", 1)
    graph.add((run, REG.formatVersion, Literal(version)))
    graph.add((run, REG.runId, Literal(document["run_id"])))
    if version in (2, 3):
        graph.add((run, REG.candidateSha256, Literal(document["candidate_sha256"])))
        if "combined_exit_code" in document:
            graph.add((run, REG.combinedExitCode, Literal(document["combined_exit_code"])))

    def test_node(nodeid):
        node = URIRef("urn:uad:regression:test:" + hashlib.sha256(nodeid.encode("utf-8")).hexdigest())
        graph.add((node, RDF.type, REG.TestCase))
        graph.add((node, REG.nodeId, Literal(nodeid)))
        return node

    def sequence(subject, predicate, ids):
        # Lists retain order AND repeated executions; RDF set semantics must
        # not silently collapse duplicates before Counter checks see them.
        head = BNode() if ids else RDF.nil
        if ids:
            Collection(graph, head, [test_node(nodeid) for nodeid in ids])
        graph.add((subject, predicate, head))

    plan = document["plan"]
    sequence(run, REG.eligibleTests, plan["eligible"])
    sequence(run, REG.policyExcludedTests, plan["policy_excluded"])
    for path, digest in sorted(plan["source_fingerprint"].items()):
        node = BNode()
        graph.add((run, REG.sourceFingerprint, node))
        graph.add((node, RDF.type, REG.SourceFingerprint))
        graph.add((node, REG.relativePath, Literal(path)))
        graph.add((node, REG.sha256, Literal(digest)))
    for number in _phase_numbers(version):
        phase = URIRef(str(run) + f":phase:{number}")
        graph.add((run, REG.phase, phase))
        graph.add((phase, RDF.type, REG.RegressionPhase))
        graph.add((phase, REG.phaseNumber, Literal(number)))
        sequence(phase, REG.selectedTests, plan[f"phase{number}"])
        result = document["results"].get(str(number))
        if result is None:
            continue
        node = BNode()
        graph.add((phase, REG.result, node))
        graph.add((node, RDF.type, REG.PhaseResult))
        graph.add((node, REG.complete, Literal(result["complete"])))
        if "status" in result:
            graph.add((node, REG.status, Literal(result["status"])))
        if "exit_code" in result:
            graph.add((node, REG.exitCode, Literal(result["exit_code"])))
        if version in (2, 3):
            for key, predicate in (("candidate_sha256", REG.candidateSha256),
                                   ("log_sha256", REG.logSha256)):
                if key in result:
                    graph.add((node, predicate, Literal(result[key])))
            for key, predicate in (("started_at", REG.startedAt), ("finished_at", REG.finishedAt)):
                if key in result:
                    graph.add((node, predicate, Literal(_utc_text(result[key]), datatype=XSD.dateTime)))
        if version == 3 and "execution_platform" in result:
            graph.add((node, REG.executionPlatform, Literal(result["execution_platform"])))
        for key, predicate in (("started", REG.startedTests), ("finished", REG.finishedTests)):
            if key in result:
                sequence(node, predicate, result[key])
        if "outcomes" in result:
            # An explicit container distinguishes an empty outcome map from
            # an execution that has not yet produced a result.
            summary = BNode()
            graph.add((node, REG.outcomeSummary, summary))
            graph.add((summary, RDF.type, REG.OutcomeSummary))
            for label, count in sorted(result["outcomes"].items()):
                outcome = BNode()
                graph.add((summary, REG.outcome, outcome))
                graph.add((outcome, REG.label, Literal(label)))
                graph.add((outcome, REG["count"], Literal(count)))
    temporary = MANIFEST.with_suffix(".ttl.tmp")
    graph.serialize(destination=str(temporary), format="turtle", encoding="utf-8")
    temporary.replace(MANIFEST)


def load_manifest(path=None):
    """Read our RDF vocabulary, rejecting ambiguous or malformed records."""
    graph = Graph()
    try:
        graph.parse(MANIFEST if path is None else path, format="turtle")
    except Exception:
        raise ValueError("Missing or invalid Turtle manifest.") from None

    def one(subject, predicate):
        values = list(graph.objects(subject, predicate))
        if len(values) != 1:
            raise ValueError("Manifest property must have exactly one value.")
        return values[0]

    def value(subject, predicate, expected):
        term = one(subject, predicate)
        if not isinstance(term, Literal):
            raise ValueError("Expected an RDF literal.")
        decoded = term.toPython()
        if type(decoded) is not expected:
            raise ValueError("Incorrect RDF literal type.")
        return decoded

    def sequence(subject, predicate):
        head = one(subject, predicate)
        seen = set()
        ids = []
        while head != RDF.nil:
            if head in seen:
                raise ValueError("Cyclic RDF list.")
            seen.add(head)
            test = one(head, RDF.first)
            ids.append(value(test, REG.nodeId, str))
            head = one(head, RDF.rest)
        return ids

    runs = list(graph.subjects(RDF.type, REG.RegressionRun))
    if len(runs) != 1:
        raise ValueError("Expected exactly one regression run.")
    run = runs[0]
    version = value(run, REG.formatVersion, int)
    if version not in (1, 2, 3):
        raise ValueError("Unsupported RDF manifest version.")
    document = {"run_id": value(run, REG.runId, str), "plan": {}, "results": {}}
    if version in (2, 3):
        if run != URIRef("urn:uad:regression:run:" + document["run_id"]):
            raise ValueError("Run IRI and identifier disagree.")
        document["format_version"] = version
        document["candidate_sha256"] = value(run, REG.candidateSha256, str)
        if (run, REG.combinedExitCode, None) in graph:
            document["combined_exit_code"] = value(run, REG.combinedExitCode, int)
    plan = document["plan"]
    plan["eligible"] = sequence(run, REG.eligibleTests)
    plan["policy_excluded"] = sequence(run, REG.policyExcludedTests)
    plan["source_fingerprint"] = {}
    for node in graph.objects(run, REG.sourceFingerprint):
        path = value(node, REG.relativePath, str)
        if path in plan["source_fingerprint"]:
            raise ValueError("Duplicate source fingerprint path.")
        plan["source_fingerprint"][path] = value(node, REG.sha256, str)
    numbers = set()
    for phase in graph.objects(run, REG.phase):
        number = value(phase, REG.phaseNumber, int)
        if number not in _phase_numbers(version) or number in numbers:
            raise ValueError("Invalid or duplicate regression phase.")
        if version in (2, 3) and phase != URIRef(str(run) + f":phase:{number}"):
            raise ValueError("Phase IRI does not belong to this run.")
        numbers.add(number)
        plan[f"phase{number}"] = sequence(phase, REG.selectedTests)
        results = list(graph.objects(phase, REG.result))
        if not results:
            continue
        if len(results) != 1:
            raise ValueError("Duplicate phase result.")
        node = results[0]
        result = {"complete": value(node, REG.complete, bool)}
        for key, predicate, kind in (("status", REG.status, str), ("exit_code", REG.exitCode, int)):
            if (node, predicate, None) in graph:
                result[key] = value(node, predicate, kind)
        if version in (2, 3):
            for key, predicate in (("candidate_sha256", REG.candidateSha256),
                                   ("log_sha256", REG.logSha256)):
                if (node, predicate, None) in graph:
                    result[key] = value(node, predicate, str)
            for key, predicate in (("started_at", REG.startedAt), ("finished_at", REG.finishedAt)):
                if (node, predicate, None) in graph:
                    result[key] = _utc_text(value(node, predicate, datetime))
        if version == 3 and (node, REG.executionPlatform, None) in graph:
            result["execution_platform"] = value(node, REG.executionPlatform, str)
        for key, predicate in (("started", REG.startedTests), ("finished", REG.finishedTests)):
            if (node, predicate, None) in graph:
                result[key] = sequence(node, predicate)
        if (node, REG.outcomeSummary, None) in graph:
            summary = one(node, REG.outcomeSummary)
            result["outcomes"] = {}
            for outcome in graph.objects(summary, REG.outcome):
                label = value(outcome, REG.label, str)
                count = value(outcome, REG["count"], int)
                if label in result["outcomes"] or count < 0:
                    raise ValueError("Invalid outcome count or duplicate label.")
                result["outcomes"][label] = count
        if result["complete"]:
            selected = plan[f"phase{number}"]
            if (result.get("exit_code") not in (0, 1)
                    or Counter(result.get("started", [])) != Counter(selected)
                    or Counter(result.get("finished", [])) != Counter(selected)):
                raise ValueError("Completed phase lacks exact execution evidence.")
        document["results"][str(number)] = result
    if numbers != set(_phase_numbers(version)):
        raise ValueError("Every phase must be defined.")
    return document


def review_phase_1_evidence():
    """Review the saved run without starting a phase or changing its evidence."""
    try:
        document = load_manifest()
    except (OSError, ValueError) as exc:
        return {"can_proceed_to_phase_2": False, "run_id": None, "errors": [str(exc)]}
    if document.get("format_version") == 3:
        verdicts, errors = _v2_phase_evidence(document, ROOT, 1)
        errors.extend(_candidate_errors(document, ROOT))
        errors.extend(_partition_errors(document["plan"]))
        errors.extend(_phase1_required_errors(document["plan"], verdicts))
        return {"can_proceed_to_phase_2": not errors, "run_id": document["run_id"], "errors": errors}
    return _review_phase_1(document)


def _required_pass_errors(lines, required, result):
    """Match full pytest node IDs, including parameter values containing spaces."""
    errors = []
    passed = Counter()
    by_file = {}
    for node in required:
        by_file.setdefault(node.partition("::")[0], []).append(node)
    current = None
    for line in lines:
        if line.startswith("tests/") and "::" in line:
            current = None
            node, _, suffix = line.partition("::")
            if not suffix:
                continue
            # Pytest may print a prompt or captured output before the verdict.
            for candidate in by_file.get(node, ()):
                if line.startswith(candidate) and line[len(candidate):len(candidate)+1] in ("", " "):
                    current = candidate
                    line = line[len(candidate):]
                    break
        if current:
            tokens = line.split()
            if any(status in tokens for status in ("SKIPPED", "FAILED", "ERROR", "XFAIL", "XPASS")):
                errors.append(f"Required case did not pass: {current}")
                current = None
            elif "PASSED" in tokens:
                passed[current] += 1
                current = None
    for node in sorted(required):
        if passed[node] != 1:
            errors.append(f"Expected exactly one Phase 1 pass for {node}")
    if result.get("outcomes", {}).get("call:passed", 0) < len(required):
        errors.append("Phase 1 manifest has too few passes for the required cases.")
    return errors


def _review_phase_1(document, *, required=()):
    # load_manifest has already checked started and finished IDs against the selection.
    run_id = document["run_id"]
    plan = document["plan"]
    result = document["results"].get("1", {})
    errors = []
    if not run_id.strip() or not plan["phase1"]:
        errors.append("Missing run ID or empty Phase 1 selection.")
    if not result.get("complete") or result.get("exit_code") != 0:
        errors.append("The manifest lacks a successful, complete Phase 1 result.")

    try:
        lines = (ROOT / "regression-phase-1.log").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        errors.append("Phase 1 log is missing or unreadable.")
    else:
        expected = (
            ("Run ", f"Run {run_id}: {len(plan['eligible'])} eligible tests"),
            ("Phase 1:", f"Phase 1: {len(plan['phase1'])}; Phase 2: {len(plan['phase2'])}; "
                         "overlap: 0; omitted eligible tests: 0"),
            ("Phase 1 finished all selected tests:",
             "Phase 1 finished all selected tests: True; pytest exit code: 0"),
        )
        errors.extend(_log_errors(lines, expected, 1))
        if required:
            errors.extend(_required_pass_errors(lines, required, result))
    return {"can_proceed_to_phase_2": not errors, "run_id": run_id, "errors": errors}


def _log_errors(lines, expected, phase):
    errors = []
    previous = -1
    for prefix, required in expected:
        matches = [(i, line) for i, line in enumerate(lines) if line.startswith(prefix)]
        if len(matches) != 1 or matches[0][1] != required or matches[0][0] <= previous:
            errors.append(f"Missing, conflicting or out-of-order Phase {phase} log evidence: {required}")
        else:
            previous = matches[0][0]
    return errors


def review_phase_2_evidence(*, phase_1_plan, phase_1_revision, candidate_revision,
                            two_credits_replenished, combined_exit_code):
    """Review saved evidence against the retained Phase 1 baseline and operator inputs."""
    try:
        document = load_manifest()
    except (OSError, ValueError) as exc:
        return {"accepted": False, "run_id": None, "errors": [str(exc)]}

    errors = _review_phase_1(document)["errors"]
    run_id = document["run_id"]
    plan = document["plan"]
    errors.extend(_baseline_errors(plan, phase_1_plan, phase_1_revision, candidate_revision,
                                   two_credits_replenished, combined_exit_code))
    errors.extend(_phase_2_errors(document))
    return {"accepted": not errors, "run_id": run_id, "errors": errors}


def _baseline_errors(plan, phase_1_plan, phase_1_revision, candidate_revision,
                     two_credits_replenished, combined_exit_code):
    errors = []
    if not isinstance(phase_1_revision, str) or not phase_1_revision.strip() or candidate_revision != phase_1_revision:
        errors.append("Missing or changed candidate revision.")
    if plan != phase_1_plan:
        errors.append("The test selection or source fingerprint changed since Phase 1.")
    if two_credits_replenished is not True:
        errors.append("Replenishment of two development credits was not confirmed.")
    if type(combined_exit_code) is not int or combined_exit_code != 0:
        errors.append("The combined batch exit code must be recorded and zero.")

    return errors


def _phase_2_errors(document, *, require_exact=False, require_passes=False):
    errors = []
    run_id = document["run_id"]
    plan = document["plan"]
    result = document["results"].get("2", {})
    count = len(plan["phase2"])
    if not count or not result.get("complete") or result.get("exit_code") != 0:
        errors.append("The manifest lacks a successful, complete Phase 2 result.")
    # A checkpoint prompt alone does not prove that the operator confirmed it.
    if result.get("outcomes") != {"call:passed": count}:
        errors.append("Every interactive test must have a passing outcome.")

    try:
        lines = (ROOT / "regression-phase-2.log").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        errors.append("Phase 2 log is missing or unreadable.")
    else:
        raw_lines = lines.copy()
        # The runner captures IT-75 prompts but does not echo the operator's input.
        for index, line in enumerate(lines):
            if "Type SESSION IDENTIFIED (or anything else to stop):" in line:
                lines[index] = "SESSION IDENTIFIED"
            elif "Type SESSION ENDED (or anything else to fail):" in line:
                lines[index] = "SESSION ENDED"
        first = len(plan["phase1"])
        expected = (
            ("Run ", f"Run {run_id}: {len(plan['eligible'])} eligible tests"),
            ("Phase 1:", f"Phase 1: {first}; Phase 2: {count}; overlap: 0; omitted eligible tests: 0"),
            ("Executing Phase ", f"Executing Phase 2: {count}; deferred to other phase: {first}"),
            ("SESSION IDENTIFIED", "SESSION IDENTIFIED"),
            ("SESSION ENDED", "SESSION ENDED"),
            ("Phase 2 finished all selected tests:",
             "Phase 2 finished all selected tests: True; pytest exit code: 0"),
        )
        if require_exact:
            expected += (("Combined execution covers every eligible test exactly once:",
                          "Combined execution covers every eligible test exactly once: True"),)
        expected += (
            ("Phase 1 exit code:", "Phase 1 exit code: 0; Phase 2 exit code: 0"),
        )
        errors.extend(_log_errors(lines, expected, 2))
        if require_passes:
            # Verbose pytest output can put PASSED after a multiline operator prompt.
            observed = []
            current = None
            for line in raw_lines:
                fields = line.split()
                if not fields:
                    continue
                if fields[0].startswith("tests/") and "::" in fields[0]:
                    current = fields[0]
                if current and "PASSED" in fields:
                    observed.append(current)
                    current = None
            if Counter(observed) != Counter(plan["phase2"]):
                errors.append("Phase 2 log lacks exact interactive passing results.")
    return errors


def review_combined_coverage():
    """Check both logs and the exact partition of the saved eligible test IDs."""
    try:
        document = load_manifest()
    except (OSError, ValueError) as exc:
        return {"accepted": False, "run_id": None, "errors": [str(exc)]}

    if document.get("format_version") == 3:
        return verify_precommit_evidence(project_root=ROOT)
    return _combined_coverage(document)


def _combined_coverage(document, *, require_passes=False, required=()):
    if document.get("format_version") == 3:
        report = verify_precommit_evidence(project_root=ROOT)
        errors = list(report["errors"])
        if required:
            verdicts, phase_errors = _v2_phase_evidence(document, ROOT, 1)
            errors.extend(phase_errors)
            if any(verdicts.get(node) != "PASSED" for node in required):
                errors.append("Required Phase 1 cases did not all pass.")
        return {"accepted": report["accepted"] and not errors,
                "run_id": report["run_id"], "errors": errors}
    errors = _review_phase_1(document, required=required)["errors"]
    errors.extend(_phase_2_errors(document, require_exact=True, require_passes=require_passes))
    plan = document["plan"]
    eligible = set(plan["eligible"])
    if not eligible or "" in eligible or len(eligible) != len(plan["eligible"]):
        errors.append("The eligible inventory must contain unique, nonempty test IDs.")

    # load_manifest compares both started and finished multisets to each completed
    # phase's selection. Verify that the selections themselves are exact, too.
    first, second = plan["phase1"], plan["phase2"]
    if set(first).intersection(second):
        errors.append("A test was selected in both phases.")
    selected = Counter(first + second)
    if any(count > 1 for count in selected.values()):
        errors.append("A selected test ID occurs more than once.")
    if eligible - selected.keys():
        errors.append("Eligible tests were omitted from the phase selections.")
    if selected.keys() - eligible:
        errors.append("A phase selected tests outside the eligible inventory.")
    return {"accepted": not errors, "run_id": document["run_id"], "errors": errors}


def review_precommit_regression(*, phase_1_plan, phase_1_revision, candidate_revision,
                                phase_1_finished, phase_2_started, expected_run_id,
                                combined_exit_code, two_credits_replenished, required_phase_1=None):
    """Read saved evidence once per review. Batch times and revision come from the reviewer."""
    decision = dict(accepted=False, fresh_phase_1_required=True, candidate_revision=candidate_revision,
                    run_id=None, passed_interactive=[], errors=[])
    errors = decision["errors"]
    try:
        document = load_manifest()
    except (OSError, ValueError) as exc:
        errors.append(str(exc))
        return decision

    decision["run_id"] = document["run_id"]
    if document.get("format_version") == 3:
        errors.append("Use verify_precommit_evidence for the three-phase run.")
        return decision
    plan = document["plan"]
    # Default to the IT-99 acceptance suite. Other reviews can supply their
    # own independently collected focused inventory, including missing cases.
    required = (set(required_phase_1) if required_phase_1 is not None else
                {node for node in plan["phase1"] if node.startswith("tests/test_it_99_")})
    if not required or not required.issubset(plan["phase1"]):
        errors.append("Required acceptance inventory is empty or missing from Phase 1.")
    errors.extend(_combined_coverage(document, require_passes=True, required=required)["errors"])
    errors.extend(_baseline_errors(plan, phase_1_plan, phase_1_revision, candidate_revision,
                                   two_credits_replenished, combined_exit_code))
    if expected_run_id != document["run_id"]:
        errors.append("Run ID differs from the retained Phase 1 record.")
    if (not all(isinstance(t, datetime) and t.utcoffset() is not None
                for t in (phase_1_finished, phase_2_started))
            or phase_1_finished >= phase_2_started):
        errors.append("Phase 1 must finish before Phase 2 starts.")

    # Exact coverage already proves one start and finish per selected node.
    # Also require the interactive files in the right phase and individual passes.
    def files(nodes):
        return {node.partition("::")[0] for node in nodes}

    if files(plan["phase2"]) != INTERACTIVE_FILES or files(plan["phase1"]) & INTERACTIVE_FILES:
        errors.append("The required hosted journey must run in Phase 2.")
    if errors:
        return decision

    decision["passed_interactive"] = list(plan["phase2"])
    decision["fresh_phase_1_required"] = False
    decision["accepted"] = True
    return decision


def _candidate_errors(document, root):
    errors = []
    declared = document["plan"]["source_fingerprint"]
    required = {"pyproject.toml", "regression_phase_runner.py",
                "run-regression-phase-1.bat", "run-regression-phase-2.bat"}
    if document.get("format_version") == 3:
        required.add("run-regression-phase-3.bat")
        required.add(LINUX_NATIVE_FILE)
    if (not required.issubset(declared)
            or not any(path.startswith("app/") for path in declared)
            or not any(path.startswith("tests/") for path in declared)):
        errors.append("Candidate fingerprint lacks application, test or runner sources.")
    if document.get("candidate_sha256") != _candidate_digest(declared):
        errors.append("Candidate digest does not match its source fingerprints.")
    try:
        current = source_fingerprint(root)
    except (OSError, ValueError):
        errors.append("Candidate source inventory is unavailable.")
    else:
        if current != declared:
            errors.append("Current candidate sources differ from the regression candidate.")
    return errors


def _partition_errors(plan):
    eligible = plan["eligible"]
    excluded = plan["policy_excluded"]
    three = "phase3" in plan
    numbers = (1, 2, 3) if three else (1, 2)
    selections = [plan[f"phase{number}"] for number in numbers]
    errors = []
    if (not all(selections) or not eligible or any(not node for node in eligible)
            or len(eligible) != len(set(eligible))):
        errors.append("Eligible inventory or phase selection is empty or duplicated.")
    if Counter(node for selection in selections for node in selection) != Counter(eligible):
        errors.append("Phase selections do not partition the eligible tests exactly once.")
    if (set(excluded) & set(eligible) or len(excluded) != len(set(excluded))):
        errors.append("Policy exclusions conflict with the eligible inventory.")
    ui_phase = numbers[-1]
    manual = [node for node in eligible if node.partition("::")[0] in INTERACTIVE_FILES]
    if ({node.partition("::")[0] for node in manual} != INTERACTIVE_FILES
            or Counter(plan[f"phase{ui_phase}"]) != Counter(manual)):
        errors.append(f"Interactive tests must run in their assigned Phase {ui_phase}.")
    if three:
        native = [node for node in eligible if _is_linux_native(node)]
        if not LINUX_REQUIRED_NODES.issubset(native):
            errors.append("Required native Linux cases are missing from the eligible inventory.")
        if Counter(plan["phase2"]) != Counter(native):
            errors.append("Only the native Linux cases must run in Phase 2.")
        unattended = [node for node in eligible if node not in set(native + manual)]
        if Counter(plan["phase1"]) != Counter(unattended):
            errors.append("Only unattended non-native tests must run in Phase 1.")
    return errors


_VERDICT = re.compile(
    r"(?:^|\s)(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XFAILED|XPASS)"
    r"(?:\s+\([^\n]*\))?(?:\s+\[\s*\d+%\])?\s*$"
)


def _log_verdicts(lines, selected, number):
    """Read pytest's node-ID and terminal-verdict lines, including prompts.

    The manifest's ordered start/finish lists remain the authoritative
    execution inventory; log verdicts independently identify passed cases.
    """
    errors, seen, verdicts = [], [], {}
    by_file = {}
    for node in selected:
        by_file.setdefault(node.partition("::")[0], []).append(node)
    for nodes in by_file.values():
        nodes.sort(key=len, reverse=True)
    current = None
    for line in lines:
        if line.startswith("tests/") and "::" in line:
            if current is not None:
                errors.append(f"Phase {number} log lacks a verdict for {current}.")
            current = next(
                (node for node in by_file.get(line.partition("::")[0], ())
                 if line.startswith(node) and line[len(node):len(node)+1] in ("", " ", "\t")),
                None,
            )
            if current is None:
                errors.append(f"Phase {number} log contains an unselected test.")
                continue
            seen.append(current)
            line = line[len(current):]
        if current is not None:
            match = _VERDICT.search(line)
            if match:
                if current in verdicts:
                    errors.append(f"Phase {number} log repeats a test verdict.")
                verdicts[current] = match.group(1)
                current = None
    if current is not None or Counter(seen) != Counter(selected) or set(verdicts) != set(selected):
        errors.append(f"Phase {number} log lacks exactly one verdict per selected test.")
    return verdicts, errors


def _v2_phase_evidence(document, root, number):
    plan = document["plan"]
    selected = plan[f"phase{number}"]
    result = document["results"].get(str(number), {})
    errors = []
    if (result.get("complete") is not True or result.get("exit_code") != 0
            or result.get("status") not in (None, "sealed")
            or Counter(result.get("started", [])) != Counter(selected)
            or Counter(result.get("finished", [])) != Counter(selected)):
        errors.append(f"Phase {number} has no complete, successful exact execution.")
    if result.get("candidate_sha256") != document.get("candidate_sha256"):
        errors.append(f"Phase {number} candidate differs from the run candidate.")
    try:
        start = _utc_text(result.get("started_at"))
        finish = _utc_text(result.get("finished_at"))
        if datetime.fromisoformat(start) >= datetime.fromisoformat(finish):
            raise ValueError("Phase did not finish after it started.")
    except (ValueError, TypeError):
        errors.append(f"Phase {number} has missing or invalid execution times.")
        return {}, errors
    try:
        raw = (root / f"regression-phase-{number}.log").read_bytes()
        lines = raw.decode("utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return {}, errors + [f"Phase {number} log is missing or unreadable."]
    if result.get("log_sha256") != hashlib.sha256(raw).hexdigest():
        errors.append(f"Phase {number} log does not match its sealed digest.")
    version = document.get("format_version", 2)
    other = len(plan["eligible"]) - len(selected)
    expected = (
        ("Run ", f"Run {document['run_id']}: {len(plan['eligible'])} eligible tests"),
        ("Phase 1:", _partition_line(plan)),
        ("Existing policy exclusions:", f"Existing policy exclusions: {len(plan['policy_excluded'])} (listed in regression-partition.ttl)"),
        ("Executing Phase ", f"Executing Phase {number}: {len(selected)}; deferred to other phase: {other}"),
        ("Candidate SHA-256:", f"Candidate SHA-256: {document['candidate_sha256']}"),
        (f"Phase {number} started at:", f"Phase {number} started at: {start}"),
        (f"Phase {number} finished all selected tests:",
         f"Phase {number} finished all selected tests: True; pytest exit code: 0"),
        (f"Phase {number} finished at:", f"Phase {number} finished at: {finish}"),
    )
    if version == 3:
        platform = result.get("execution_platform")
        if platform not in ("win32", "linux") or (number == 2 and platform != "linux"):
            errors.append(f"Phase {number} has an invalid execution platform.")
        expected = expected[:5] + (("Execution platform:", f"Execution platform: {platform}"),) + expected[5:]
    log_errors = _log_errors(lines, expected, number)
    errors.extend(log_errors)
    if number == _phase_numbers(version)[-1]:
        exits = "; ".join(f"Phase {n} exit code: 0" for n in _phase_numbers(version))
        errors.extend(_log_errors(lines, (
            ("Combined execution covers every eligible test exactly once:",
             "Combined execution covers every eligible test exactly once: True"),
            ("Phase 1 exit code:", exits),
            ("Combined regression exit code:", "Combined regression exit code: 0"),
        ), number))
    if log_errors:
        return {}, errors
    begin = lines.index(f"Phase {number} started at: {start}") + 1
    end = lines.index(f"Phase {number} finished all selected tests: True; pytest exit code: 0")
    verdicts, verdict_errors = _log_verdicts(lines[begin:end], selected, number)
    errors.extend(verdict_errors)
    counts = Counter(verdicts.values())
    outcomes = result.get("outcomes", {})
    skipped = sum(counts[key] for key in ("SKIPPED", "XFAIL", "XFAILED"))
    if (set(outcomes) - {"call:passed", "setup:skipped", "call:skipped"}
            or outcomes.get("call:passed", 0) != counts["PASSED"]
            or outcomes.get("setup:skipped", 0) + outcomes.get("call:skipped", 0) != skipped
            or counts["PASSED"] + skipped != len(selected)):
        errors.append(f"Phase {number} outcomes and log verdicts do not establish GREEN.")
    if version == 3 and number in (2, 3) and counts["PASSED"] != len(selected):
        errors.append(f"Every selected Phase {number} case must pass; skips are not acceptable.")
    return verdicts, errors


def _required_files_pass(nodes, verdicts, required_files):
    by_file = {}
    for node in nodes:
        by_file.setdefault(node.partition("::")[0], []).append(node)
    return all(
        path in by_file and all(verdicts.get(node) == "PASSED" for node in by_file[path])
        for path in required_files
    )


def _phase1_required_errors(plan, verdicts):
    errors = []
    focused = [node for node in plan["phase1"] if node.startswith("tests/test_it_100_")]
    if not focused or any(verdicts.get(node) != "PASSED" for node in focused):
        errors.append("Required IT-100 focused cases are missing or nonpassing in Phase 1.")
    if not _required_files_pass(plan["phase1"], verdicts, BILLING_FILES):
        errors.append("Required billing workflow evidence is missing or nonpassing.")
    return errors


def verify_precommit_evidence(*, project_root=None):
    """Offline read-only review of sealed regression artifacts.

    This is a regression decision only; it neither dispatches validation nor
    authorizes a Git commit or substitutes for the separate hosted coverage gate.
    """
    decision = {
        "status": "BLOCKED", "accepted": False, "run_id": None,
        "candidate_sha256": None, "phase1_completed_before_phase2": False,
        "phase_exit_codes": {}, "combined_exit_code": None,
        "eligible_test_count": 0, "started_test_count": 0, "finished_test_count": 0,
        "verified_required_workflows": {
            "authorized_customer_validation": False, "billing": False,
            "access_denial": False, "sign_out": False,
        },
        "errors": [],
    }
    errors = decision["errors"]
    try:
        root = Path(ROOT if project_root is None else project_root).resolve(strict=True)
        document = load_manifest(root / "regression-partition.ttl")
    except (OSError, ValueError) as exc:
        errors.append(str(exc))
        return decision
    decision["run_id"] = document["run_id"]
    version = document.get("format_version")
    if version not in (2, 3):
        errors.append("Version-1 evidence lacks candidate and phase seals; start a fresh Phase 1.")
        return decision
    if version == 2 and _requires_three_phases(root):
        errors.append("Two-phase evidence cannot approve a three-phase candidate; start a fresh Phase 1.")
        return decision
    numbers = _phase_numbers(version)
    ui_phase = numbers[-1]
    if version == 3:
        decision["phase2_completed_before_phase3"] = False
        decision["verified_required_workflows"]["native_linux_core_protection"] = False
    plan, results = document["plan"], document["results"]
    decision["candidate_sha256"] = document["candidate_sha256"]
    decision["eligible_test_count"] = len(plan["eligible"])
    decision["combined_exit_code"] = document.get("combined_exit_code")
    if not document["run_id"].strip():
        errors.append("Missing regression run ID.")
    errors.extend(_candidate_errors(document, root))
    errors.extend(_partition_errors(plan))
    passes = {}
    for number in numbers:
        result = results.get(str(number), {})
        if "exit_code" in result:
            decision["phase_exit_codes"][number] = result["exit_code"]
        decision["started_test_count"] += len(result.get("started", []))
        decision["finished_test_count"] += len(result.get("finished", []))
        verdicts, phase_errors = _v2_phase_evidence(document, root, number)
        passes[number] = verdicts
        errors.extend(phase_errors)
    for earlier, later in zip(numbers, numbers[1:]):
        key = f"phase{earlier}_completed_before_phase{later}"
        try:
            decision[key] = (
                datetime.fromisoformat(results[str(earlier)]["finished_at"])
                < datetime.fromisoformat(results[str(later)]["started_at"])
            )
        except (KeyError, TypeError, ValueError):
            pass
        if not decision[key]:
            errors.append(f"Phase {earlier} must finish before Phase {later} starts.")
    if (decision["phase_exit_codes"] != dict.fromkeys(numbers, 0)
            or decision["combined_exit_code"] != 0):
        errors.append("All phase exits and the combined exit must be recorded as zero.")
    errors.extend(_phase1_required_errors(plan, passes[1]))
    workflows = decision["verified_required_workflows"]
    for name, number, required in (
        ("authorized_customer_validation", ui_phase, VALIDATION_FILES),
        ("billing", 1, BILLING_FILES), ("access_denial", ui_phase, ACCESS_FILES),
        ("sign_out", ui_phase, SIGN_OUT_FILES),
    ):
        workflows[name] = _required_files_pass(plan[f"phase{number}"], passes[number], required)
        if not workflows[name]:
            errors.append(f"Missing or nonpassing required workflow: {name}.")
    # Every interactive node must pass, even if a new parameter was added.
    if any(passes[ui_phase].get(node) != "PASSED" for node in plan[f"phase{ui_phase}"]):
        errors.append("Not every interactive case passed.")
    if version == 3:
        native_green = (LINUX_REQUIRED_NODES.issubset(plan["phase2"])
                        and all(passes[2].get(node) == "PASSED" for node in plan["phase2"])
                        and results.get("2", {}).get("execution_platform") == "linux")
        workflows["native_linux_core_protection"] = native_green
        if not native_green:
            errors.append("Missing or nonpassing required native Linux security evidence.")
    if not errors:
        decision["status"] = "GREEN"
        decision["accepted"] = True
    return decision


def review_release_evidence(*, project_root=None, candidate_build, hosted_coverage_inputs):
    """Review two independent release gates, without executing either suite.

    candidate_build is the reviewer's identified hosted build for this
    candidate; the regression verifier independently checks the current
    local source fingerprint. A supplied PASS label is not coverage evidence.
    This report is a review decision, not a Git command or deployment action.
    """
    from app.services.gse_constraint_sources import evaluate_coverage_gate

    regression = verify_precommit_evidence(project_root=project_root)
    hosted = {"status": "BLOCKED", "issues": []}
    if not isinstance(candidate_build, str) or not candidate_build.strip():
        hosted["issues"].append("Missing reviewed hosted candidate build.")
    elif not isinstance(hosted_coverage_inputs, dict):
        hosted["issues"].append("Missing or invalid hosted coverage evidence.")
    elif hosted_coverage_inputs.get("build") != candidate_build:
        hosted["issues"].append("Hosted coverage evidence belongs to a different build.")
    else:
        try:
            hosted = evaluate_coverage_gate(**hosted_coverage_inputs)
        except (TypeError, ValueError, KeyError, AttributeError):
            hosted["issues"].append("Malformed or incomplete hosted coverage evidence.")

    regression_accepted = regression["accepted"] is True and regression["status"] == "GREEN"
    hosted_accepted = hosted.get("status") == "PASS" and not hosted.get("issues")
    return {
        "candidate_build": candidate_build,
        "regression_status": "GREEN" if regression_accepted else "BLOCKED",
        "hosted_coverage_status": "PASS" if hosted_accepted else "BLOCKED",
        "commit_allowed": regression_accepted and hosted_accepted,
        "fresh_phase_1_required": not regression_accepted,
        "regression": regression,
        "hosted_coverage": hosted,
    }


def _continuation_errors(document, root, phase, started_at=None):
    if document.get("format_version") != 3:
        return ["A fresh three-phase Phase 1 is required."]
    errors = _candidate_errors(document, root)
    plan, results = document["plan"], document["results"]
    errors.extend(_partition_errors(plan))
    if any(str(n) in results for n in range(phase, 4)):
        errors.append("This or a later phase already started; start a fresh Phase 1.")
    for n in range(1, phase):
        verdicts, phase_errors = _v2_phase_evidence(document, root, n)
        errors.extend(phase_errors)
        if n == 1:
            errors.extend(_phase1_required_errors(plan, verdicts))
        try:
            end = datetime.fromisoformat(results[str(n)]["finished_at"])
            next_start = (results[str(n+1)]["started_at"] if n+1 < phase else started_at)
            if next_start is not None and end >= datetime.fromisoformat(next_start):
                errors.append(f"Phase {n} must finish before the following phase starts.")
        except (KeyError, TypeError, ValueError):
            errors.append(f"Missing or invalid time evidence for Phase {n}.")
    return errors


def worker(phase, *, run_id=None, candidate_sha256=None, started_at=None):
    import pytest

    started_at = _utc_text(started_at or _now())
    if candidate_sha256 is None:
        candidate_sha256 = _candidate_digest(source_fingerprint())

    if sys.platform not in ("win32", "linux") or (phase == 2 and sys.platform != "linux"):
        print("Phase 2 requires a native Linux Python interpreter.", file=sys.stderr)
        return 1

    baseline = None
    if phase != 1:
        try:
            baseline = load_manifest()
            errors = _continuation_errors(baseline, ROOT, phase, started_at)
            if (baseline.get("candidate_sha256") != candidate_sha256
                    or (run_id is not None and baseline.get("run_id") != run_id)):
                errors.append("Run or candidate identity does not match Phase 1.")
            if errors:
                raise ValueError(" ".join(errors))
        except (OSError, ValueError) as exc:
            print(f"Regression cannot continue: {exc}", file=sys.stderr)
            return 1

    class Partition:
        def __init__(self):
            self.document = None
            self.selected = []
            self.started = []
            self.finished = []
            self.excluded = []
            self.selecting = False
            self.outcomes = Counter()

        def pytest_deselected(self, items):
            if not self.selecting:
                self.excluded.extend(item.nodeid for item in items)

        @pytest.hookimpl(hookwrapper=True, tryfirst=True)
        def pytest_collection_modifyitems(self, session, config, items):
            # Run AFTER the existing collection policy, including canonical
            # artifact exclusions. Never substitute a file glob for collection.
            yield
            if session.testsfailed:
                raise pytest.UsageError("Collection failed; partition cannot be certified.")
            eligible = [item.nodeid for item in items]
            if len(eligible) != len(set(eligible)):
                raise pytest.UsageError("Duplicate collected node IDs; refusing to run.")
            fingerprints = source_fingerprint()
            if _candidate_digest(fingerprints) != candidate_sha256:
                raise pytest.UsageError("Candidate sources changed during collection.")
            if phase == 2:
                # Collect only the governed native node IDs. Windows-specific
                # modules and interactive tests need not be imported on Linux.
                self.document = baseline
                plan = baseline["plan"]
                if Counter(eligible) != Counter(plan["phase2"]):
                    raise pytest.UsageError("Linux collection differs from the sealed Phase 2 selection.")
                if fingerprints != plan["source_fingerprint"]:
                    raise pytest.UsageError("Linux candidate differs from Phase 1.")
            else:
                native = [node for node in eligible if _is_linux_native(node)]
                manual = [node for node in eligible if node.partition("::")[0] in INTERACTIVE_FILES]
                deferred = set(native + manual)
                first = [node for node in eligible if node not in deferred]
                plan = {
                    "eligible": eligible,
                    "phase1": first,
                    "phase2": native,
                    "phase3": manual,
                    "policy_excluded": sorted(self.excluded),
                    "source_fingerprint": fingerprints,
                }
                errors = _partition_errors(plan)
                if errors:
                    raise pytest.UsageError(" ".join(errors))
                if phase == 1:
                    self.document = {
                        "run_id": run_id or uuid4().hex, "format_version": 3,
                        "candidate_sha256": candidate_sha256, "plan": plan, "results": {},
                    }
                    errors = _candidate_errors(self.document, ROOT)
                    if errors:
                        raise pytest.UsageError(" ".join(errors))
                else:
                    self.document = baseline
                    if self.document["plan"] != plan:
                        raise pytest.UsageError("Collection or candidate sources changed since Phase 1.")
            selected_ids = set(plan[f"phase{phase}"])
            selected = [item for item in items if item.nodeid in selected_ids]
            other = [item for item in items if item.nodeid not in selected_ids]
            self.selected = [item.nodeid for item in selected]
            self.document["results"][str(phase)] = {
                "complete": False, "status": "running",
                "candidate_sha256": candidate_sha256, "started_at": started_at,
                "execution_platform": sys.platform,
            }
            save_manifest(self.document)
            self.selecting = True
            config.hook.pytest_deselected(items=other)
            self.selecting = False
            items[:] = selected
            total = len(plan["eligible"])
            print(f"\nRun {self.document['run_id']}: {total} eligible tests")
            print(_partition_line(plan))
            print(f"Existing policy exclusions: {len(plan['policy_excluded'])} (listed in regression-partition.ttl)")
            print(f"Executing Phase {phase}: {len(selected)}; deferred to other phase: {total-len(selected)}", flush=True)
            print(f"Candidate SHA-256: {candidate_sha256}")
            print(f"Execution platform: {sys.platform}")
            print(f"Phase {phase} started at: {started_at}", flush=True)

        def pytest_runtest_logstart(self, nodeid, location):
            self.started.append(nodeid)

        def pytest_runtest_logfinish(self, nodeid, location):
            self.finished.append(nodeid)

        def pytest_runtest_logreport(self, report):
            if report.when == "call" or report.failed or report.skipped:
                self.outcomes[f"{report.when}:{report.outcome}"] += 1

        def pytest_sessionfinish(self, session, exitstatus):
            if self.document is None or not self.selected:
                return
            # A test may fail or skip normally; neither is silently called GREEN.
            complete = (
                Counter(self.started) == Counter(self.selected)
                and Counter(self.finished) == Counter(self.selected)
                and int(exitstatus) in {0, 1}
            )
            self.document["results"][str(phase)] = {
                "complete": complete,
                "exit_code": int(exitstatus),
                "candidate_sha256": candidate_sha256,
                "started_at": started_at,
                "execution_platform": sys.platform,
                "started": self.started,
                "finished": self.finished,
                "outcomes": dict(self.outcomes),
            }
            save_manifest(self.document)
            print(f"\nPhase {phase} finished all selected tests: {complete}; pytest exit code: {int(exitstatus)}")
            if phase == 3 and complete:
                results = self.document["results"]
                expected = Counter(self.document["plan"]["eligible"])
                exact = all(
                    Counter(node for n in (1, 2, 3) for node in results[str(n)][key]) == expected
                    for key in ("started", "finished")
                )
                print(f"Combined execution covers every eligible test exactly once: {exact}")
                print("; ".join(f"Phase {n} exit code: {results[str(n)]['exit_code']}"
                                for n in (1, 2, 3)), flush=True)

    plugin = Partition()
    targets = baseline["plan"]["phase2"] if phase == 2 else ["tests"]
    options = [] if phase == 2 else ["--headed"]
    result = int(pytest.main([
        *targets, *options, "-s", "-vv", "--tb=long", "--durations=10",
        "--maxfail=0", "--color=no", "-p", "no:cacheprovider",
    ], plugins=[plugin]))
    # All Linux and interactive cases must actually pass, not merely skip.
    if result == 0:
        document = plugin.document
        current = document["results"].get(str(phase), {}) if document else {}
        if not current.get("complete"):
            result = 1
        elif phase in (2, 3) and current["outcomes"] != {"call:passed": len(plugin.selected)}:
            result = 1
        elif phase == 3:
            results = document["results"]
            expected = Counter(document["plan"]["eligible"])
            if (any(not results[str(n)].get("complete") or results[str(n)].get("exit_code") != 0
                    for n in (1, 2, 3))
                    or any(Counter(node for n in (1, 2, 3) for node in results[str(n)][key]) != expected
                           for key in ("started", "finished"))):
                result = 1
    return result


def _archive_previous_evidence(project_root, *, archive_id):
    """Preserve all available active artifacts before a new Phase 1.

    Archive even unreadable-as-evidence (but readable-as-bytes) or incomplete
    runs. Never parse or reconstruct rejected evidence, and never overwrite
    an earlier archive. Leave originals untouched if archival fails.
    """
    root = Path(project_root).resolve(strict=True)
    originals = []
    for name in ("regression-partition.ttl", "regression-phase-1.log",
                 "regression-phase-2.log", "regression-phase-3.log",
                 "regression-phase-2-linux.log"):
        source = root / name
        if source.is_symlink() or source.resolve() != source:
            raise ValueError(f"Cannot safely archive linked evidence: {name}")
        if source.exists():
            if not source.is_file():
                raise ValueError(f"Cannot archive non-file evidence: {name}")
            originals.append(source)
    if not originals:
        return

    archive_root = root / "regression-evidence-archive"
    if archive_root.is_symlink() or archive_root.resolve() != archive_root:
        raise ValueError("Cannot archive evidence into a linked directory.")
    archive_root.mkdir(exist_ok=True)
    completed = archive_root / archive_id
    pending = archive_root / (".pending-" + archive_id)
    if completed.exists() or completed.is_symlink():
        raise ValueError("Regression evidence archive already exists.")
    pending.mkdir()
    for source in originals:
        destination = pending / source.name
        with source.open("rb") as reader, destination.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
        with source.open("rb") as reader, destination.open("rb") as stored:
            if hashlib.file_digest(reader, "sha256").digest() != hashlib.file_digest(
                    stored, "sha256").digest():
                raise ValueError(f"Evidence changed while being archived: {source.name}")
    # Publish only after every available file is copied and verified. A failure
    # leaves the original files (and any partial .pending archive) intact.
    pending.rename(completed)


def _prepare_phase(phase):
    """Establish the candidate identity before opening/replacing a phase log."""
    fingerprints = source_fingerprint()
    candidate_sha256 = _candidate_digest(fingerprints)
    if phase == 1:
        run_id = uuid4().hex
        _archive_previous_evidence(ROOT, archive_id=run_id)
        return run_id, candidate_sha256
    document = load_manifest()
    errors = _continuation_errors(document, ROOT, phase)
    if (document["plan"]["source_fingerprint"] != fingerprints
            or document.get("candidate_sha256") != candidate_sha256):
        errors.append("Candidate sources changed since Phase 1.")
    if errors:
        raise ValueError(" ".join(errors))
    return document["run_id"], candidate_sha256


def _phase_document_for_sealing(phase, run_id, candidate_sha256, started_at, exit_code):
    """Check the actual worker result and candidate again after the child exits."""
    try:
        document = load_manifest()
        if (document.get("format_version") != 3 or document["run_id"] != run_id
                or document["candidate_sha256"] != candidate_sha256):
            raise ValueError("Worker did not produce evidence for this invocation.")
        current = document["results"][str(phase)]
        if current.get("candidate_sha256") != candidate_sha256 or current.get("started_at") != started_at:
            raise ValueError("Worker phase identity does not match its invocation.")
    except (OSError, ValueError, KeyError):
        # Do not stamp an old run or fabricate a missing worker result.
        return None, exit_code or 1, "No matching worker result to seal."
    try:
        unchanged = source_fingerprint() == document["plan"]["source_fingerprint"]
    except (OSError, ValueError):
        unchanged = False
    if not unchanged:
        return document, exit_code or 1, "Candidate changed during regression execution."
    if exit_code == 0 and (current.get("exit_code") != 0 or current.get("complete") is not True):
        return document, 1, "Worker exited without a complete passing phase result."
    return document, exit_code, None


def _log_line(log, text):
    data = ("\n" + text + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    log.write(data)
    log.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", nargs="?", type=int, choices=(1, 2, 3))
    parser.add_argument("--verify-precommit", action="store_true",
                        help="Review the saved regression evidence without running tests.")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--run-id", help=argparse.SUPPRESS)
    parser.add_argument("--candidate-sha256", help=argparse.SUPPRESS)
    parser.add_argument("--started-at", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.verify_precommit:
        if args.phase is not None or args.worker:
            parser.error("Offline review does not accept a regression phase.")
        report = verify_precommit_evidence(project_root=ROOT)
        print(json.dumps(report, indent=2))
        return 0 if report["accepted"] else 1
    if args.phase is None:
        parser.error("Specify a phase or --verify-precommit.")
    os.chdir(ROOT)
    # Do not allow inherited pytest selectors/maxfail flags to hide coverage.
    os.environ.pop("PYTEST_ADDOPTS", None)
    # Cover collection, both workers and their child processes, including gaps between tests.
    os.environ["UAD_REGRESSION"] = "1"
    os.environ["PYTHONUNBUFFERED"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"
    if args.worker:
        return worker(args.phase, run_id=args.run_id, candidate_sha256=args.candidate_sha256,
                      started_at=args.started_at)
    try:
        run_id, candidate_sha256 = _prepare_phase(args.phase)
    except (OSError, ValueError) as exc:
        print(f"Regression cannot start: {exc}", file=sys.stderr)
        return 1
    started_at = _now()
    log_path = ROOT / f"regression-phase-{args.phase}.log"
    command = [
        sys.executable, "-B", "-u", str(Path(__file__).resolve()), str(args.phase), "--worker",
        "--run-id", run_id, "--candidate-sha256", candidate_sha256, "--started-at", started_at,
    ]
    if args.phase == 2 and sys.platform == "win32":
        # WSL inherits the project working directory. The Linux worker uses
        # the same candidate files and the Linux-specific virtual environment.
        command = ["wsl.exe", "-d", WSL_DISTRO, "--", WSL_PYTHON,
                   "-B", "-u", "regression_phase_runner.py", *command[4:]]
    with log_path.open("wb") as log:
        try:
            child = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL if args.phase in (1, 2) else None,
            )
        except OSError as exc:
            _log_line(log, f"Phase {args.phase} worker could not start: {exc}")
            return 1
        try:
            while True:
                chunk = os.read(child.stdout.fileno(), 4096)
                if not chunk:
                    break
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                log.write(chunk)
                log.flush()
            exit_code = child.wait()
        except KeyboardInterrupt:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait()
            exit_code = 2
        finally:
            child.stdout.close()
        document, exit_code, problem = _phase_document_for_sealing(
            args.phase, run_id, candidate_sha256, started_at, exit_code,
        )
        finished_at = _now()
        if problem:
            _log_line(log, problem)
        _log_line(log, f"Phase {args.phase} finished at: {finished_at}")
        if args.phase == 3:
            _log_line(log, f"Combined regression exit code: {exit_code}")

    # Only the parent can seal the entire log, including pytest's terminal
    # summary and the actual subprocess exit. Never hash a partially open log.
    if document is not None:
        current = document["results"][str(args.phase)]
        # Record the worker's actual process exit, including a nonpassing
        # native or interactive outcome rejected after pytest returned zero.
        current["exit_code"] = exit_code
        if exit_code not in (0, 1):
            current["complete"] = False
        current["finished_at"] = finished_at
        current["log_sha256"] = hashlib.sha256(log_path.read_bytes()).hexdigest()
        current["status"] = "sealed" if exit_code == 0 else "failed"
        if args.phase == 3:
            document["combined_exit_code"] = exit_code
        try:
            save_manifest(document)
        except (OSError, ValueError):
            print("Regression evidence could not be sealed.", file=sys.stderr)
            return exit_code or 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
