"""IT-97R16S2: Review isolated Phase 1 evidence without launching either phase."""
import pytest

import regression_phase_runner as runner


@pytest.mark.parametrize("case", [
    "success", "missing_log", "missing_manifest", "invalid_manifest", "wrong_run",
    "wrong_count", "missing_summary", "log_incomplete", "log_failed", "no_phase_result",
    "manifest_incomplete", "manifest_failed", "missing_start", "missing_finish",
])
def test_require_a_successful_unattended_phase(case, tmp_path, monkeypatch):
    log = tmp_path / "regression-phase-1.log"
    manifest = tmp_path / "regression-partition.ttl"
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "MANIFEST", manifest)
    run_id = "a" * 32
    selected = ["tests/test_example.py::test_first", "tests/test_example.py::test_second"]
    interactive = ["tests/test_interactive.py::test_sign_in"]
    result = {
        "complete": case != "manifest_incomplete",
        "exit_code": 1 if case == "manifest_failed" else 0,
        "started": selected[:1] if case == "missing_start" else selected,
        "finished": selected[:1] if case == "missing_finish" else selected,
        "outcomes": {"passed": 1, "failed": 1} if case == "manifest_failed" else {"passed": 2},
    }
    document = {
        "run_id": run_id,
        "plan": {
            "eligible": selected + interactive, "phase1": selected, "phase2": interactive,
            "policy_excluded": [], "source_fingerprint": {"tests/test_example.py": "c" * 64},
        },
        "results": {} if case == "no_phase_result" else {"1": result},
    }
    if case == "invalid_manifest":
        manifest.write_text("invalid Turtle", encoding="utf-8")
    elif case != "missing_manifest":
        runner.save_manifest(document)

    log_id = "b" * 32 if case == "wrong_run" else run_id
    count = 1 if case == "wrong_count" else len(selected)
    lines = [
        f"Run {log_id}: 3 eligible tests",
        f"Phase 1: {count}; Phase 2: 1; overlap: 0; omitted eligible tests: 0",
    ]
    if case != "missing_summary":
        complete = case != "log_incomplete"
        code = 1 if case == "log_failed" else 0
        lines.append(f"Phase 1 finished all selected tests: {complete}; pytest exit code: {code}")
    if case != "missing_log":
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    before = {path: path.read_bytes() for path in tmp_path.iterdir()}
    if case == "success":
        assert runner.load_manifest() == document
    review = runner.review_phase_1_evidence()
    assert review["can_proceed_to_phase_2"] is (case == "success")
    if case == "success":
        assert review["run_id"] == run_id
        assert not review["errors"]
    else:
        assert review["errors"]
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == before
