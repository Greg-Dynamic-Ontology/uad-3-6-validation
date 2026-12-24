"""Review synthetic evidence only. Never launch either regression phase from pytest."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import regression_phase_runner as runner


def _valid_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "MANIFEST", tmp_path / "regression-partition.ttl")
    run_id = "a" * 32
    revision = "b" * 40
    name = "test_it_99_r8_s1_check_each_deployment_independently"
    first = [f"tests/{name}.py::test_check_each_deployment_independently[both-ready-qa]"]
    second = []
    for filename in sorted(runner.INTERACTIVE_FILES):
        name = Path(filename).stem
        if name.startswith("test_it_66_r2_s2_"):
            name = name.replace("_close_new_cycle", "_closes_new_cycle") + "[chromium]"
        second.append(f"{filename}::{name}")
    assert len(second) == 5
    plan = dict(eligible=first + second, phase1=first, phase2=second, policy_excluded=[],
                source_fingerprint={node.split("::")[0]: "c" * 64 for node in first + second})
    results = {}
    for phase, ids in enumerate((first, second), 1):
        results[str(phase)] = dict(complete=True, exit_code=0, started=ids, finished=ids,
                                   outcomes={"call:passed": len(ids)})
        lines = [
            f"Run {run_id}: {len(first + second)} eligible tests",
            f"Phase 1: {len(first)}; Phase 2: {len(second)}; overlap: 0; omitted eligible tests: 0",
            f"Executing Phase {phase}: {len(ids)}; deferred to other phase: {len(first + second)-len(ids)}",
        ]
        for node in ids:
            if "test_it_75_" in node:
                lines.extend(["SESSION IDENTIFIED", "SESSION ENDED"])
            lines.append(f"{node} PASSED")
        lines.append(f"Phase {phase} finished all selected tests: True; pytest exit code: 0")
        if phase == 2:
            lines.extend(["Combined execution covers every eligible test exactly once: True",
                          "Phase 1 exit code: 0; Phase 2 exit code: 0"])
        (tmp_path / f"regression-phase-{phase}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    runner.save_manifest(dict(run_id=run_id, plan=plan, results=results))

    finished = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    return dict(
        phase_1_plan=deepcopy(plan), phase_1_revision=revision, candidate_revision=revision,
        phase_1_finished=finished, phase_2_started=finished + timedelta(minutes=5),
        expected_run_id=run_id, combined_exit_code=0, two_credits_replenished=True,
    )


@pytest.mark.parametrize("defect", [
    "incomplete-sign-in", "missing-log", "mismatched-run", "required-case-skipped",
    "omitted-test", "duplicate-test", "changed-candidate",
    "phase-1-failed", "phase-2-failed", "combined-failed",
])
def test_reject_incomplete_regression_evidence(tmp_path, monkeypatch, defect):
    inputs = _valid_evidence(tmp_path, monkeypatch)
    assert runner.review_precommit_regression(**inputs)["accepted"], "Invalid control evidence"
    document = runner.load_manifest()
    first = document["results"]["1"]
    second = document["results"]["2"]
    log1 = tmp_path / "regression-phase-1.log"
    log2 = tmp_path / "regression-phase-2.log"

    def replace(path, old, new):
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new), encoding="utf-8")

    if defect == "incomplete-sign-in":
        node = next(n for n in second["started"] if "test_it_66_r1_s1_" in n)
        replace(log2, node + " PASSED", node + " FAILED")
        second["outcomes"] = {"call:passed": len(second["started"]) - 1, "call:failed": 1}
    elif defect == "missing-log":
        log2.unlink()  # Isolated fixture under tmp_path only.
    elif defect == "mismatched-run":
        replace(log2, inputs["expected_run_id"], "d" * 32)
    elif defect == "required-case-skipped":
        replace(log1, first["started"][0] + " PASSED", first["started"][0] + " SKIPPED")
        first["outcomes"] = {"setup:skipped": 1}
    elif defect == "omitted-test":
        first["finished"].clear()
    elif defect == "duplicate-test":
        first["started"].append(first["started"][0])
    elif defect == "changed-candidate":
        inputs["candidate_revision"] = "e" * 40
    elif defect == "phase-1-failed":
        first["exit_code"] = 1
    elif defect == "phase-2-failed":
        second["exit_code"] = 1
    elif defect == "combined-failed":
        inputs["combined_exit_code"] = 1
    runner.save_manifest(document)

    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    decision = runner.review_precommit_regression(**inputs)
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert decision["accepted"] is False, f"Unsafe acceptance for {defect}"
    assert decision["errors"]
    assert decision.get("fresh_phase_1_required") is True, "Require a fresh Phase 1 after correction"
