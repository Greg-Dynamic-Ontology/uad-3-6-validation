"""Review synthetic evidence only. Never launch either regression phase from pytest."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import regression_phase_runner as runner


def test_require_both_regression_phases_on_the_same_candidate_before_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "MANIFEST", tmp_path / "regression-partition.ttl")
    run_id = "a" * 32
    revision = "b" * 40
    first = [f"tests/{Path(__file__).name}::test_require_both_regression_phases_on_the_same_candidate_before_commit"]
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
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    assert runner.review_combined_coverage()["accepted"]

    # The reviewer supplies revision, batch timing and exit evidence outside pytest logs.
    review = getattr(runner, "review_precommit_regression", None)
    assert callable(review), "Missing unified same-candidate pre-commit regression review"
    finished = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    decision = review(
        phase_1_plan=deepcopy(plan), phase_1_revision=revision, candidate_revision=revision,
        phase_1_finished=finished, phase_2_started=finished + timedelta(minutes=5),
        expected_run_id=run_id, combined_exit_code=0, two_credits_replenished=True,
    )
    assert decision["accepted"] and not decision["errors"]
    assert decision["run_id"] == run_id and decision["candidate_revision"] == revision
    assert sorted(decision["passed_interactive"]) == second
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before
