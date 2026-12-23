"""IT-97R16S3: Review interactive evidence without running regression or signing in."""
from copy import deepcopy

import pytest

import regression_phase_runner as runner


@pytest.mark.parametrize("case", [
    "success", "phase1_failed", "credits_not_confirmed", "changed_revision",
    "changed_selection", "changed_fingerprint", "wrong_run", "missing_log",
    "missing_identified", "missing_ended", "reversed_checkpoints", "missing_summary",
    "log_incomplete", "log_failed", "missing_phase_result", "manifest_incomplete",
    "manifest_failed", "missing_finish", "combined_failed", "combined_unknown",
])
def test_require_a_successful_interactive_phase_on_the_same_revision(case, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "MANIFEST", tmp_path / "regression-partition.ttl")
    run_id = "a" * 32
    first = ["tests/test_example.py::test_first"]
    second = ["tests/test_it_75_r2_s1_sign_out_from_customer_account_page.py"
              "::test_it_75_r2_s1_sign_out_from_customer_account_page"]
    plan = {
        "eligible": first + second, "phase1": first, "phase2": second,
        "policy_excluded": [], "source_fingerprint": {"tests/test_example.py": "c" * 64},
    }
    original_plan = deepcopy(plan)
    if case == "changed_selection":
        first = ["tests/test_example.py::test_replacement"]
        plan.update(phase1=first, eligible=first + second)
    if case == "changed_fingerprint":
        plan["source_fingerprint"]["tests/test_example.py"] = "d" * 64

    def result(ids, failed):
        return {"complete": True, "started": ids, "finished": ids, "exit_code": int(failed),
                "outcomes": {"call:failed" if failed else "call:passed": 1}}

    results = {"1": result(first, case == "phase1_failed")}
    if case != "missing_phase_result":
        results["2"] = result(second, case == "manifest_failed")
        if case == "manifest_incomplete":
            results["2"]["complete"] = False
        if case == "missing_finish":
            results["2"]["finished"] = []
    runner.save_manifest({"run_id": run_id, "plan": plan, "results": results})

    counts = "Phase 1: 1; Phase 2: 1; overlap: 0; omitted eligible tests: 0"
    prior = int(case == "phase1_failed")
    (tmp_path / "regression-phase-1.log").write_text(
        f"Run {run_id}: 2 eligible tests\n{counts}\n"
        f"Phase 1 finished all selected tests: True; pytest exit code: {prior}\n", encoding="utf-8")
    log_id = "b" * 32 if case == "wrong_run" else run_id
    lines = [f"Run {log_id}: 2 eligible tests", counts,
             "Executing Phase 2: 1; deferred to other phase: 1", second[0]]
    checkpoints = ["SESSION IDENTIFIED", "SESSION ENDED"]
    if case == "reversed_checkpoints":
        checkpoints.reverse()
    elif case == "missing_identified":
        checkpoints.pop(0)
    elif case == "missing_ended":
        checkpoints.pop()
    lines.extend(checkpoints)
    code = int(case == "log_failed")
    if case != "missing_summary":
        lines.append(f"Phase 2 finished all selected tests: {case != 'log_incomplete'}; pytest exit code: {code}")
    lines.extend(["Combined execution covers every eligible test exactly once: True",
                  f"Phase 1 exit code: {prior}; Phase 2 exit code: {code}"])
    if case != "missing_log":
        (tmp_path / "regression-phase-2.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # The batch file reports the combined exit code outside the pytest log.
    before = {path: path.read_bytes() for path in tmp_path.iterdir()}
    review = runner.review_phase_2_evidence(
        phase_1_plan=original_plan, phase_1_revision="e" * 40,
        candidate_revision="f" * 40 if case == "changed_revision" else "e" * 40,
        two_credits_replenished=case != "credits_not_confirmed",
        combined_exit_code={"combined_failed": 1, "combined_unknown": None}.get(case, 0),
    )
    assert review["accepted"] is (case == "success")
    if case == "success":
        assert review["run_id"] == run_id
        assert not review["errors"]
    else:
        assert review["errors"]
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == before
