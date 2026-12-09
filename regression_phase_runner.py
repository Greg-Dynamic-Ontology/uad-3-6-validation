"""Run the existing regression suite in two audited human-input phases.

Save beside pyproject.toml. Does not change tests, fixtures, or assertions.
Phase 1 starts a new run; Phase 2 continues that run. Do not edit test sources
between phases. Existing conftest deselections remain in force.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import os
from pathlib import Path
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


def source_fingerprint():
    # Only Python test/support files and pytest configuration; never secrets.
    paths = sorted((ROOT / "tests").rglob("*.py"))
    paths += [ROOT / "pyproject.toml", Path(__file__).resolve()]
    return {
        p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in paths
    }


def save_manifest(document):
    """Persist queryable RDF relationships, never JSON embedded in literals."""
    graph = Graph()
    graph.bind("reg", REG)
    graph.bind("xsd", XSD)
    run = URIRef("urn:uad:regression:run:" + document["run_id"])
    graph.add((run, RDF.type, REG.RegressionRun))
    graph.add((run, REG.formatVersion, Literal(1)))
    graph.add((run, REG.runId, Literal(document["run_id"])))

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
    for number in (1, 2):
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


def load_manifest():
    """Read our RDF vocabulary, rejecting ambiguous or malformed records."""
    graph = Graph()
    try:
        graph.parse(MANIFEST, format="turtle")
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
    if value(run, REG.formatVersion, int) != 1:
        raise ValueError("Unsupported RDF manifest version.")
    document = {"run_id": value(run, REG.runId, str), "plan": {}, "results": {}}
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
        if number not in (1, 2) or number in numbers:
            raise ValueError("Invalid or duplicate regression phase.")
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
    if numbers != {1, 2}:
        raise ValueError("Both phases must be defined.")
    return document


def worker(phase):
    import pytest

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
            present = {node.split("::", 1)[0] for node in eligible}
            missing = INTERACTIVE_FILES - present
            if missing:
                raise pytest.UsageError("Expected interactive files missing: " + ", ".join(sorted(missing)))
            second = [node for node in eligible if node.split("::", 1)[0] in INTERACTIVE_FILES]
            first = [node for node in eligible if node not in set(second)]
            if set(first) & set(second) or set(first) | set(second) != set(eligible):
                raise pytest.UsageError("Partition has a gap or overlap.")
            plan = {
                "eligible": eligible,
                "phase1": first,
                "phase2": second,
                "policy_excluded": sorted(self.excluded),
                "source_fingerprint": source_fingerprint(),
            }
            if phase == 1:
                self.document = {"run_id": uuid4().hex, "plan": plan, "results": {}}
            else:
                try:
                    self.document = load_manifest()
                except (OSError, ValueError):
                    raise pytest.UsageError("Run Phase 1 first; its partition manifest is missing or invalid.")
                if self.document.get("plan") != plan:
                    raise pytest.UsageError("Collection or test sources changed since Phase 1. Start a new Phase 1 run.")
                result = self.document.get("results", {}).get("1", {})
                if not result.get("complete"):
                    raise pytest.UsageError("Phase 1 did not finish every selected test. Resolve interruption and rerun Phase 1.")
                if result.get("exit_code") != 0:
                    raise pytest.UsageError("IS-1: Phase 1 must be GREEN before interactive regression. Fix failures and start a new Phase 1 run.")
                if "2" in self.document["results"]:
                    raise pytest.UsageError("Phase 2 already ran or started for this manifest. Start a new Phase 1 run to avoid duplicate execution.")
            selected_ids = set(plan[f"phase{phase}"])
            selected = [item for item in items if item.nodeid in selected_ids]
            other = [item for item in items if item.nodeid not in selected_ids]
            self.selected = [item.nodeid for item in selected]
            self.document["results"][str(phase)] = {"complete": False, "status": "running"}
            save_manifest(self.document)
            self.selecting = True
            config.hook.pytest_deselected(items=other)
            self.selecting = False
            items[:] = selected
            print(f"\nRun {self.document['run_id']}: {len(eligible)} eligible tests")
            print(f"Phase 1: {len(first)}; Phase 2: {len(second)}; overlap: 0; omitted eligible tests: 0")
            print(f"Existing policy exclusions: {len(self.excluded)} (listed in regression-partition.ttl)")
            print(f"Executing Phase {phase}: {len(selected)}; deferred to other phase: {len(other)}", flush=True)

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
                "started": self.started,
                "finished": self.finished,
                "outcomes": dict(self.outcomes),
            }
            save_manifest(self.document)
            print(f"\nPhase {phase} finished all selected tests: {complete}; pytest exit code: {int(exitstatus)}")
            if phase == 2 and complete:
                prior = self.document["results"]["1"]
                combined = prior["started"] + self.started
                expected = self.document["plan"]["eligible"]
                exact = Counter(combined) == Counter(expected)
                print(f"Combined execution covers every eligible test exactly once: {exact}")
                print(f"Phase 1 exit code: {prior['exit_code']}; Phase 2 exit code: {int(exitstatus)}", flush=True)

    plugin = Partition()
    result = int(pytest.main([
        "tests", "--headed", "-s", "-vv", "--tb=long", "--durations=10",
        "--maxfail=0", "-p", "no:cacheprovider",
    ], plugins=[plugin]))
    # Phase 2 reports combined failure even if Phase 2 itself passes.
    if phase == 2 and result == 0 and plugin.document:
        result = plugin.document["results"]["1"].get("exit_code", 1)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", type=int, choices=(1, 2))
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.chdir(ROOT)
    # Do not allow inherited pytest selectors/maxfail flags to hide coverage.
    os.environ.pop("PYTEST_ADDOPTS", None)
    os.environ["PYTHONUNBUFFERED"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"
    if args.worker:
        return worker(args.phase)
    log_path = ROOT / f"regression-phase-{args.phase}.log"
    command = [sys.executable, "-B", "-u", str(Path(__file__).resolve()), str(args.phase), "--worker"]
    with log_path.open("wb") as log:
        child = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            # Phase 1 must never wait for an unexpected terminal response.
            stdin=subprocess.DEVNULL if args.phase == 1 else None,
        )
        try:
            while True:
                chunk = os.read(child.stdout.fileno(), 4096)
                if not chunk:
                    break
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                log.write(chunk)
                log.flush()
            return child.wait()
        except KeyboardInterrupt:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait()
            return 2
        finally:
            child.stdout.close()


if __name__ == "__main__":
    raise SystemExit(main())
