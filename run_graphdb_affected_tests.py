"""Rerun precisely the 52 GraphDB-unavailable cases from the pre-commit run."""
import json
from pathlib import Path
import subprocess
import sys
from urllib.request import urlopen

TESTS = json.loads(r'''
[
  "tests/test_it_64_r4_s1_reject_conflicting_changes_that_jointly_violate_shape.py::test_it_64_r4_s1_reject_conflicting_changes_that_jointly_violate_shape",
  "tests/test_it_64_r4_s2_reject_update_based_on_obsolete_resource_version.py::test_it_64_r4_s2_reject_update_based_on_obsolete_resource_version",
  "tests/test_it_64_r6_s1_activate_compatible_shape_version.py::test_it_64_r6_s1_activate_compatible_shape_version",
  "tests/test_it_65_r2_s1_create_customer_account.py::test_it_65_r2_s1_create_customer_account[solo]",
  "tests/test_it_65_r2_s1_create_customer_account.py::test_it_65_r2_s1_create_customer_account[company]",
  "tests/test_it_65_r2_s5_avoid_duplicate_accounts_when_creation_is_retried.py::test_it_65_r2_s5_avoid_duplicate_accounts_when_creation_is_retried[solo]",
  "tests/test_it_65_r2_s5_avoid_duplicate_accounts_when_creation_is_retried.py::test_it_65_r2_s5_avoid_duplicate_accounts_when_creation_is_retried[company]",
  "tests/test_it_65_r3_s1_list_accounts_available_to_signed_in_user.py::test_it_65_r3_s1_list_accounts_available_to_signed_in_user",
  "tests/test_it_65_r3_s2_view_selected_customer_account.py::test_it_65_r3_s2_view_selected_customer_account",
  "tests/test_it_65_r4_s1_update_account_information.py::test_it_65_r4_s1_update_account_information[solo]",
  "tests/test_it_65_r4_s1_update_account_information.py::test_it_65_r4_s1_update_account_information[company]",
  "tests/test_it_65_r4_s2_reject_invalid_update.py::test_it_65_r4_s2_reject_invalid_update[solo]",
  "tests/test_it_65_r4_s2_reject_invalid_update.py::test_it_65_r4_s2_reject_invalid_update[company]",
  "tests/test_it_65_r4_s3_reject_unauthorized_update.py::test_it_65_r4_s3_reject_unauthorized_update",
  "tests/test_it_65_r4_s4_detect_conflicting_updates.py::test_it_65_r4_s4_detect_conflicting_updates",
  "tests/test_it_65_r5_s1_associate_user_with_existing_company_account.py::test_it_65_r5_s1_associate_user_with_existing_company_account[owner]",
  "tests/test_it_65_r5_s1_associate_user_with_existing_company_account.py::test_it_65_r5_s1_associate_user_with_existing_company_account[billing administrator]",
  "tests/test_it_65_r5_s1_associate_user_with_existing_company_account.py::test_it_65_r5_s1_associate_user_with_existing_company_account[validator]",
  "tests/test_it_65_r5_s1_associate_user_with_existing_company_account.py::test_it_65_r5_s1_associate_user_with_existing_company_account[reviewer]",
  "tests/test_it_65_r5_s2_do_not_infer_company_membership_from_email_domain.py::test_it_65_r5_s2_do_not_infer_company_membership_from_email_domain[absent]",
  "tests/test_it_65_r5_s2_do_not_infer_company_membership_from_email_domain.py::test_it_65_r5_s2_do_not_infer_company_membership_from_email_domain[inactive]",
  "tests/test_it_65_r5_s3_remove_users_company_membership.py::test_it_65_r5_s3_remove_users_company_membership[no-other-role]",
  "tests/test_it_65_r5_s3_remove_users_company_membership.py::test_it_65_r5_s3_remove_users_company_membership[retains-validator-role]",
  "tests/test_it_65_r5_s4_prevent_removal_of_last_active_owner.py::test_it_65_r5_s4_prevent_removal_of_last_active_owner[remove]",
  "tests/test_it_65_r5_s4_prevent_removal_of_last_active_owner.py::test_it_65_r5_s4_prevent_removal_of_last_active_owner[demote]",
  "tests/test_it_65_r6_s1_close_account_with_no_outstanding_obligations.py::test_it_65_r6_s1_close_account_with_no_outstanding_obligations",
  "tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[credits]",
  "tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[work-in-progress]",
  "tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[pending-purchase]",
  "tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[payment-obligations]",
  "tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[all-blockers]",
  "tests/test_it_65_r6_s3_reject_closure_by_user_without_owner_permission.py::test_it_65_r6_s3_reject_closure_by_user_without_owner_permission",
  "tests/test_it_65_r6_s4_repeat_account_closure_request.py::test_it_65_r6_s4_repeat_account_closure_request",
  "tests/test_it_64_r1_s1_persist_and_retrieve_conforming_customer_dataset.py::test_it_64_r1_s1_persist_and_retrieve_conforming_customer_dataset",
  "tests/test_it_64_r1_s2_retrieve_committed_data_after_reconnecting.py::test_it_64_r1_s2_retrieve_committed_data_after_reconnecting",
  "tests/test_it_64_r2_s1_accept_conforming_customer_change.py::test_it_64_r2_s1_accept_conforming_customer_change",
  "tests/test_it_64_r2_s2_reject_nonconforming_customer_change.py::test_it_64_r2_s2_reject_nonconforming_customer_change",
  "tests/test_it_64_r2_s3_report_actionable_shacl_validation_failure.py::test_it_64_r2_s3_report_actionable_shacl_validation_failure",
  "tests/test_it_64_r2_s4_reject_deletion_invalidating_customer_relationships.py::test_it_64_r2_s4_reject_deletion_invalidating_customer_relationships",
  "tests/test_it_64_r3_s1_commit_related_resources_together.py::test_it_64_r3_s1_commit_related_resources_together",
  "tests/test_it_64_r3_s2_roll_back_all_changes_when_one_resource_is_invalid.py::test_it_64_r3_s2_roll_back_all_changes_when_one_resource_is_invalid",
  "tests/test_it_64_r5_s1_record_actor_and_validation_version_for_committed_change.py::test_it_64_r5_s1_record_actor_and_validation_version_for_committed_change",
  "tests/test_it_64_r5_s2_reject_change_without_attributable_actor.py::test_it_64_r5_s2_reject_change_without_attributable_actor",
  "tests/test_it_64_r6_s2_reject_incompatible_shape_version.py::test_it_64_r6_s2_reject_incompatible_shape_version",
  "tests/test_it_64_r7_s2_report_uncertain_commit_outcome.py::test_it_64_r7_s2_report_uncertain_commit_outcome",
  "tests/test_it_65_r2_s2_record_required_information_for_solo_customer_account.py::test_it_65_r2_s2_record_required_information_for_solo_customer_account[optional-omitted]",
  "tests/test_it_65_r2_s2_record_required_information_for_solo_customer_account.py::test_it_65_r2_s2_record_required_information_for_solo_customer_account[optional-supplied]",
  "tests/test_it_65_r2_s3_record_required_information_for_company_customer_account.py::test_it_65_r2_s3_record_required_information_for_company_customer_account[optional-omitted]",
  "tests/test_it_65_r2_s3_record_required_information_for_company_customer_account.py::test_it_65_r2_s3_record_required_information_for_company_customer_account[optional-supplied]",
  "tests/test_it_65_r2_s6_roll_back_incomplete_account_creation.py::test_it_65_r2_s6_roll_back_incomplete_account_creation[solo]",
  "tests/test_it_65_r2_s6_roll_back_incomplete_account_creation.py::test_it_65_r2_s6_roll_back_incomplete_account_creation[company]",
  "tests/test_it_65_r3_s3_reject_access_to_unrelated_customer_account.py::test_it_65_r3_s3_reject_access_to_unrelated_customer_account"
]
''')

def main():
    root = Path(__file__).resolve().parent
    if not (root / "pyproject.toml").is_file():
        root = Path.cwd()
    if not (root / "pyproject.toml").is_file():
        print("Run from the UAD project root.", file=sys.stderr)
        return 2
    try:
        with urlopen("http://localhost:7200/rest/repositories", timeout=5) as response:
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
    except Exception as exc:
        print(f"GraphDB preflight failed: {exc}", file=sys.stderr)
        return 2
    print(f"GraphDB reachable. Running {len(TESTS)} previously blocked cases.", flush=True)
    return subprocess.run(
        [sys.executable, "-B", "-m", "pytest", *TESTS,
         "-vv", "--tb=long", "--maxfail=0", "-p", "no:cacheprovider"],
        cwd=root, check=False,
    ).returncode

if __name__ == "__main__":
    raise SystemExit(main())