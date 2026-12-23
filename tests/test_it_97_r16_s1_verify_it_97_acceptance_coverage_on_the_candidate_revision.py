"""IT-97R16S1: Review focused evidence without launching either regression phase."""
import pytest

import regression_phase_runner as runner


QA = (
    "tests/test_it_97_r10_s1_allow_authorized_actions_for_the_qa_staff.py"
    "::test_allow_authorized_actions_for_the_qa_staff"
)
LOCAL = QA + "[run_acceptance_tests-test]"
STAGING = QA + "[run_acceptance_tests-staging]"
AUDITOR = (
    "tests/test_it_97_r15_s1_allow_authorized_actions_for_the_auditor.py"
    "::test_allow_authorized_actions_for_the_auditor[inspect_access_changes]"
)


@pytest.mark.parametrize("case", [
    "complete", "missing_example", "skipped_example", "failed_example",
    "missing_scenario", "manual_only", "different_revision", "empty_inventory",
])
def test_verify_it_97_acceptance_coverage_on_the_candidate_revision(case):
    # Small independent inventory: two examples under one scenario and a second scenario.
    inventory = {"IT-97R10S1": [LOCAL, STAGING], "IT-97R15S1": [AUDITOR]}
    outcomes = {LOCAL: "passed", STAGING: "passed", AUDITOR: "passed"}
    manual = [{"scenario_id": "IT-97R16S2", "note": "Phase 1 evidence pending"}]
    revision = "a" * 40
    if case in {"missing_example", "manual_only"}:
        del outcomes[STAGING]
        if case == "manual_only":
            manual.append({"scenario_id": "IT-97R10S1", "nodeid": STAGING, "note": "Passed manually"})
    elif case == "skipped_example":
        outcomes[STAGING] = "skipped"
    elif case == "failed_example":
        outcomes[STAGING] = "failed"
    elif case == "missing_scenario":
        del outcomes[AUDITOR]
    elif case == "different_revision":
        revision = "b" * 40
    elif case == "empty_inventory":
        inventory = {}

    review = runner.review_focused_coverage(
        inventory=inventory, outcomes=outcomes, candidate_revision="a" * 40,
        results_revision=revision, manual_evidence=manual,
    )
    assert review["accepted"] is (case == "complete")
    assert review["manual_evidence"] == manual
    assert review["automated_results"] == outcomes
    if case in {"missing_example", "manual_only", "skipped_example", "failed_example"}:
        assert review["blocking_cases"] == {"IT-97R10S1": {STAGING: outcomes.get(STAGING, "missing")}}
    elif case == "missing_scenario":
        assert review["blocking_cases"] == {"IT-97R15S1": {AUDITOR: "missing"}}
    elif case == "complete":
        assert review["blocking_cases"] == {}
