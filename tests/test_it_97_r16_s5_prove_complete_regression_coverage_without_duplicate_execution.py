"""IT-97R16S5: Review exact-once evidence without executing either phase."""
import pytest

import regression_phase_runner as runner


@pytest.mark.parametrize("case", [
    "success", "different_finish_order", "missing_manifest", "invalid_manifest",
    "missing_log_1", "missing_log_2", "wrong_run_1", "wrong_run_2", "wrong_counts",
    "duplicate_eligible", "duplicate_selection", "overlap", "omission", "unexpected_selection",
    "missing_result_1", "missing_result_2", "incomplete_phase", "missing_start", "missing_finish",
    "duplicate_start", "duplicate_finish", "swapped_phases", "missing_check", "false_check",
    "conflicting_checks",
])
def test_prove_complete_regression_coverage_without_duplicate_execution(case, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    manifest = tmp_path / "regression-partition.ttl"
    monkeypatch.setattr(runner, "MANIFEST", manifest)
    run_id = "a" * 32
    a, b, c = [f"tests/test_example.py::test_case[{value}]" for value in ("a", "b", "c")]
    eligible = [a, b, c]
    first, second = [a, b], [c]
    if case == "duplicate_eligible":
        eligible.append(a)
    elif case == "duplicate_selection":
        first.append(a)
    elif case == "overlap":
        second.append(b)
    elif case == "omission":
        first.remove(b)
    elif case == "unexpected_selection":
        second.append("tests/test_other.py::test_unselected")

    plan = {"eligible": eligible, "phase1": first, "phase2": second,
            "policy_excluded": [], "source_fingerprint": {"tests/test_example.py": "c" * 64}}
    results = {}
    for phase, ids in enumerate((first, second), 1):
        if case != f"missing_result_{phase}":
            results[str(phase)] = {
                "complete": True, "exit_code": 0, "started": ids.copy(), "finished": ids.copy(),
                "outcomes": {"call:passed": len(ids)},
            }
    if case == "different_finish_order":
        results["1"]["finished"].reverse()
    elif case == "incomplete_phase":
        results["2"]["complete"] = False
    elif case in ("missing_start", "missing_finish"):
        results["1"]["started" if case == "missing_start" else "finished"].pop()
    elif case in ("duplicate_start", "duplicate_finish"):
        # Same count, but one example replaces another.
        results["1"]["started" if case == "duplicate_start" else "finished"] = [a, a]
    elif case == "swapped_phases":
        for field in ("started", "finished"):
            results["1"][field], results["2"][field] = [a, c], [b]

    if case == "invalid_manifest":
        manifest.write_text("not valid Turtle", encoding="utf-8")
    elif case != "missing_manifest":
        runner.save_manifest({"run_id": run_id, "plan": plan, "results": results})

    for phase, ids in enumerate((first, second), 1):
        if case == f"missing_log_{phase}":
            continue
        log_id = "b" * 32 if case == f"wrong_run_{phase}" else run_id
        count = len(first) + int(case == "wrong_counts" and phase == 2)
        lines = [
            f"Run {log_id}: {len(eligible)} eligible tests",
            f"Phase 1: {count}; Phase 2: {len(second)}; overlap: 0; omitted eligible tests: 0",
            f"Executing Phase {phase}: {len(ids)}; deferred to other phase: {len(second if phase == 1 else first)}",
        ]
        if phase == 2:
            lines.extend(["SESSION IDENTIFIED", "SESSION ENDED"])
        lines.append(f"Phase {phase} finished all selected tests: True; pytest exit code: 0")
        if phase == 2:
            prefix = "Combined execution covers every eligible test exactly once: "
            if case == "conflicting_checks":
                lines.append(prefix + "False")
            if case != "missing_check":
                lines.append(prefix + str(case != "false_check"))
            lines.append("Phase 1 exit code: 0; Phase 2 exit code: 0")
        (tmp_path / f"regression-phase-{phase}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    before = {path: path.read_bytes() for path in tmp_path.iterdir()}
    review = runner.review_combined_coverage()
    assert review["accepted"] is (case in ("success", "different_finish_order"))
    if review["accepted"]:
        assert review["run_id"] == run_id
        assert not review["errors"]
    else:
        assert review["errors"]
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == before
