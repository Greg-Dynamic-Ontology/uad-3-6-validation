# UAD pre-commit regression tracker

Last updated: 2026-12-10
Status: **ACCEPTED FOR GIT COMMIT BY GREG (2026-12-10), with one recorded Phase 2 exception**

The 2026-12-10 run below is the latest result. Everything from "Original full
regression" onward is historical evidence from 2026-11-28 and is kept unchanged.

Scope: resolving regression failures and feature-file integrity issues before
committing the IT-66, IT-67, and IT-75 work.

New feature implementation is deferred until the existing work has a satisfactory
pre-commit result. IT-76 is documented but not implemented. This tracker does not
authorize code changes, discarding changes, a Git commit, or a Git push.

## 2026-12-10 pre-commit regression (latest)

Scope of the change set: IS-4 R1 to R3 tests and code, the `.gitignore`
secret-file rules, ADR-0024 (Accepted) and ADR-0025, the IT-85, IT-86 and
IS-8 feature files, the appraiser roster upload template, the terms-of-use
drafts, and the RDF required-data suite corrections for the IT-77 schema gate.

Commands, run by Greg from the project root, with GraphDB and UAD
(`run-app.bat`) running:

    run-regression-phase-1.bat
    run-app-add-2-credits.bat
    run-regression-phase-2.bat

Results reported by Greg on 2026-12-10:

| Phase | Result | Duration |
|---|---|---|
| Phase 1 (unattended) | **4,955 passed, 1 skipped, 7 deselected** | 29:06 |
| Phase 2 (5 interactive WorkOS tests) | **3 passed, 2 failed** | not recorded |

Phase 2 exception:

- IT-66R1S1 (`tests/test_it_66_r1_s1_reach_account_validation_after_sign_in.py`)
  timed out because the operator stepped away and missed the 3-minute hosted
  sign-in window. This is an operator-timing failure, not a product failure.
- IT-75R2S1 (`tests/test_it_75_r2_s1_sign_out_from_customer_account_page.py`)
  failed as a knock-on effect of the missed sign-in.
- No change in this set touches sign-in or sign-out. The previous Phase 2
  run (2026-12-08) reported 5 passed.

Decision: Greg accepted the run for a Git commit on 2026-12-10 ("Since we have
not done any in the log=in, log-out space I and willing to say commit with a
message and move on.", quoted as written). The two Phase 2 tests should pass on the next
attended Phase 2 run; rerun them before the next release decision.

Not verified in this entry: the reasons for the 7 deselections (existing
conftest deselections), and the exact Phase 2 failure text (summarized from
Greg's report). Logs: `regression-phase-1.log`, `regression-phase-2.log`,
`regression-partition.ttl`.

This acceptance covers a local Git commit only. It does not authorize a Git
push or deployment.

## Original full regression

User-reported result:

    45 failed, 4769 passed, 2 deselected, 19 errors in 1506.88s (0:25:06)

There were 64 unsuccessful test results, not necessarily 64 distinct defects.
The original full-run command and complete tracebacks are not available in this
tracker. The supplied failure-summary lines are preserved in full below.
The reasons for the two deselections have not been verified for that run.

Original evidence:

    C:\Users\grego\.codex\attachments\b5a82255-2f09-4c44-8bb1-9dc995931c5b\Pasted text.txt

## Status by group

| Group | Failed | Errors | Current status |
|---|---:|---:|---|
| GraphDB unavailable at localhost:7200 | 33 | 19 | **CLEARED:** targeted rerun reported 52 passed in 291.38s |
| Pipeline responses missing stages or pipeline | 2 | 0 | **UNRESOLVED:** focused rerun still failed |
| Playwright Sync API inside asyncio loop | 7 | 0 | **UNRESOLVED:** root cause not established |
| Missing WorkOS test configuration | 1 | 0 | **UNRESOLVED setup** |
| Interactive hosted sign-in execution | 1 | 0 | **UNRESOLVED setup** |
| Missing development validation credit | 1 | 0 | **UNRESOLVED setup** |
| **Total** | **45** | **19** | **52 cleared; 12 original failures remain unresolved** |

Targeted success does not establish a new full-suite GREEN result. No IT-67
failure appears in the original supplied summary; that does not establish live
payment-provider readiness.

## Cleared: GraphDB availability

The user restored GraphDB Desktop and reported HTTP 200 from:

    http://localhost:7200/rest/repositories

The user then ran:

    .venv\Scripts\python.exe -B run_graphdb_affected_tests.py

Result: **52 passed in 291.38s (0:04:51)**.

This clears the original 33 failures and 19 errors caused by GraphDB
unavailability. Keep GraphDB running during dependent tests. Do not delete,
clear, or repurpose MISMO or other persistent repositories.

Terminal arrangement:
- **Local:** UAD server, when required.
- **Local (2):** launch GraphDB Desktop; leave its service running.
- **Local (3):** connectivity checks and test execution.

## Unresolved: two pipeline failures

- tests/test_rdf_projection_failure_reporting.py::test_rdf_projection_failure_is_recorded_and_stops_the_pipeline
  - KeyError: 'stages'
- tests/test_validation_pipeline_api.py::test_pipeline_runs_selected_stage_from_one_uploaded_appraisal
  - KeyError: 'pipeline'

User-reported focused rerun: **2 failed in 5.86s**.

Both tests expect HTTP 200 and structured pipeline reports. Missing keys alone
do not identify whether routing, serialization, execution, configuration, or an
outdated expectation caused the failure.

The assistant read both tests. Its attempted reproduction did not execute because
automatic approval review failed due to unavailable workspace credits. No
pipeline implementation correction has been provided.

Next: capture actual response bodies and complete tracebacks; diagnose before
changing code or expectations.

Run from project root in **Local (3)**:

    .venv\Scripts\python.exe -B -m pytest tests\test_rdf_projection_failure_reporting.py::test_rdf_projection_failure_is_recorded_and_stops_the_pipeline tests\test_validation_pipeline_api.py::test_pipeline_runs_selected_stage_from_one_uploaded_appraisal -vv --tb=long --showlocals --maxfail=0 -p no:cacheprovider

Redact secrets before sharing output.

## Unresolved: seven Playwright execution conflicts

All reported: "It looks like you are using Playwright Sync API inside the asyncio loop."

Affected scenarios:
- IT-66R1S1 — reach account validation after sign-in.
- IT-66R1S2 — preserve demo entry behavior.
- IT-66R1S3 — require sign-in before creating an account-owned cycle.
- IT-66R1S4 — reject a cycle request without account authorization.
- IT-75R1S1 — open the signed-out return page without authentication.
- IT-75R2S1 — sign out from the customer-account page.
- IT-75R2S4 — repeat sign-out without a valid local session.

Exact test node IDs are preserved in the original summary below.

Next: inspect shared fixtures and Playwright lifecycle, reproduce with required
prerequisites, and compare isolated versus combined execution if necessary.
A shared-fixture or test-order cause is a hypothesis, not an established diagnosis.
Passing in isolation would not alone resolve the original combined-run failure.

## Unresolved: three setup failures

| Test | Reported prerequisite problem | Required follow-up |
|---|---|---|
| IT-2R5S1 WorkOS AuthKit availability | WORKOS_CLIENT_ID and WORKOS_REDIRECT_URI absent in test context | Establish the supported test setup; server-process credentials do not necessarily propagate to the test terminal |
| IT-66R2S2 close cycle on first passing result | Hosted sign-in requires interactive headed execution | Use supported headed runner and live-server prerequisites |
| IT-66BR2S1 submit and inspect actionable result | No existing development test credit | Provision synthetic credits only in the designated development test store |

These remain unresolved until the affected tests pass under the intended
regression workflow. They are reported setup failures, not established
behavioral defects. Do not put credentials in this tracker.

## Unresolved: IT-67 / IT-76 feature-file mix-up

Read-only inspection established:

| File | Observed contents | Intended contents |
|---|---|---|
| features/IT-67-purchase-validation-credit-packages.feature | Revised IT-76 GraphDB startup/recovery feature | IT-67 account-owned validation-credit purchases |
| features/IT-76-verify-graphdb-availability-at-startup.feature | Earlier IT-76 without the three recovery choices | Revised IT-76 offering manual start, UAD-assisted start, and abort |

The misplaced IT-76 matched the latest generated IT-76 artifact.
Neither authoritative feature file has been corrected by the assistant.

### Recovery candidates

Git commit a284de9 contains the payment feature. A recovered copy is available at:

    C:\Users\grego\.codex\.chatgpt-projects\g-p-6a3a8c2114a481918e84d52107158429\outputs\IT-67-purchase-validation-credit-packages.feature

The revised IT-76 artifact is available at:

    C:\Users\grego\.codex\.chatgpt-projects\g-p-6a3a8c2114a481918e84d52107158429\outputs\IT-76-verify-graphdb-availability-at-startup.feature

These are **recovery candidates, not automatically approved replacements**.

Comparison found all 16 recovered IT-67 scenario IDs represented in current
scenario tests: R1 has 4, R2 has 3, R3 has 6, and R4 has 3. No missing scenario
IDs, changed package prices, or conflicting business outcomes were identified.
This does not prove that every approved textual revision was preserved.

Implementation/verification distinctions:
- R1S3 tests substituted terms at quote creation and acceptance, not directly at checkout.
- Hosted checkout and verification use provider substitutes in tests. The
  inspected application defaults its checkout provider to None.
- Receipt delivery means in-app HTML, not email.
- Browser checks do not establish a complete live checkout-and-return journey.
- Restart recovery is explicit reconciliation, not an automatic scheduled worker.
- Three injected storage-write failures do not establish every disk/OS guarantee.
- Bank payouts are not covered; that is a future requirement, not a regression fix.

### Agreed correction boundary

The suggestion to overwrite implemented IT-67 directly from Git was withdrawn
after the user's objection.

Before any approved correction:
1. Preserve current contents of both files.
2. Review recovery candidates against available approved revisions.
3. Agree on exact contents and destinations.
4. After correction, verify tags, titles, scenarios, and Git diff.
5. Keep IT-76 unimplemented until the existing commit blockers are resolved.

## Completion checklist

- [x] Clear the 52 GraphDB-unavailable results with a targeted rerun.
- [ ] Diagnose and resolve both pipeline failures.
- [ ] Diagnose and resolve seven Playwright execution conflicts.
- [ ] Clear all three setup failures using the intended workflow.
- [ ] Correct the feature-file mix-up after content review and approval.
- [ ] Run relevant targeted regressions after corrections.
- [ ] Run the full intended pre-commit regression with prerequisites available.
- [ ] Record exact command, counts, deselection reasons, and duration.
- [ ] Review final Git diff and staged content.
- [ ] Obtain explicit authorization for the Git commit; do not infer push authorization.

Latest full-suite rerun after fixes: **recorded 2026-12-10** (see "2026-12-10 pre-commit regression" above). The checklist items below are historical as of 2026-11-28.

## Original failure summary — historical evidence

All 45 failures and 19 errors are retained below, including the 52 now cleared.
Each line is preserved from the supplied attachment.

    FAILED tests/test_it_2_r5_s1_workos_authkit_availability.py::test_it_2_r5_s1_workos_accepts_hosted_authkit_request - AssertionError: WorkOS setup incomplete: set WORKOS_CLIENT_ID and WORKOS_REDIRECT_URI in this terminal after configuring your WorkOS environment. This is setup RED, not a failure of UAD sign-in behavior.
    FAILED tests/test_it_66_r2_s2_close_new_cycle_on_first_passing_result.py::test_it_66_r2_s2_closes_new_cycle_on_first_passing_result[chromium] - Failed: IT-64 hosted sign-in is interactive. Run utilities/customer-validation/run_it64_tests.py; it uses --headed -s. Keep the server running in its own terminal.
    FAILED tests/test_it_64_r4_s1_reject_conflicting_changes_that_jointly_violate_shape.py::test_it_64_r4_s1_reject_conflicting_changes_that_jointly_violate_shape - AssertionError: Repository 'uad-customer-test-it64-84bf1dee07744f3e8c70b7f55623823e' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_64_r4_s2_reject_update_based_on_obsolete_resource_version.py::test_it_64_r4_s2_reject_update_based_on_obsolete_resource_version - AssertionError: Repository 'uad-customer-test-it64-a95a65ee7af94605b2bc76688de55ca8' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_64_r6_s1_activate_compatible_shape_version.py::test_it_64_r6_s1_activate_compatible_shape_version - AssertionError: Repository 'uad-customer-test-it64-6cb159bba50843848af8943502803ab5' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r2_s1_create_customer_account.py::test_it_65_r2_s1_create_customer_account[solo] - AssertionError: Repository 'uad-customer-test-it64-20675155f3094811bd176d04c0809ac0' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r2_s1_create_customer_account.py::test_it_65_r2_s1_create_customer_account[company] - AssertionError: Repository 'uad-customer-test-it64-06a2e81bee61401b8166cb12163bba31' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r2_s5_avoid_duplicate_accounts_when_creation_is_retried.py::test_it_65_r2_s5_avoid_duplicate_accounts_when_creation_is_retried[solo] - AssertionError: Repository 'uad-customer-test-it64-0d41028ee11a4696b2bcfea9593a509e' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r2_s5_avoid_duplicate_accounts_when_creation_is_retried.py::test_it_65_r2_s5_avoid_duplicate_accounts_when_creation_is_retried[company] - AssertionError: Repository 'uad-customer-test-it64-c79fa031bd6a4e68a0925b171ab9ea93' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r3_s1_list_accounts_available_to_signed_in_user.py::test_it_65_r3_s1_list_accounts_available_to_signed_in_user - AssertionError: Repository 'uad-customer-test-it64-a7776a2f502e41d3b2230f1135672c09' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r3_s2_view_selected_customer_account.py::test_it_65_r3_s2_view_selected_customer_account - AssertionError: Repository 'uad-customer-test-it64-e5d5ce52454a4904a7ef51df23ab5718' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r4_s1_update_account_information.py::test_it_65_r4_s1_update_account_information[solo] - AssertionError: Repository 'uad-customer-test-it64-4bec28266f114640a6b9860230d506e9' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r4_s1_update_account_information.py::test_it_65_r4_s1_update_account_information[company] - AssertionError: Repository 'uad-customer-test-it64-15906272b0ba43f3a17a88e2d83cca80' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r4_s2_reject_invalid_update.py::test_it_65_r4_s2_reject_invalid_update[solo] - AssertionError: Repository 'uad-customer-test-it64-1ddada21eb0649a88eb193a1bac978a4' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r4_s2_reject_invalid_update.py::test_it_65_r4_s2_reject_invalid_update[company] - AssertionError: Repository 'uad-customer-test-it64-de8192db0de240ecb27d9135429e4597' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r4_s3_reject_unauthorized_update.py::test_it_65_r4_s3_reject_unauthorized_update - AssertionError: Repository 'uad-customer-test-it64-0100181ff6304451b2de52e4ce0386c5' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r4_s4_detect_conflicting_updates.py::test_it_65_r4_s4_detect_conflicting_updates - AssertionError: Repository 'uad-customer-test-it64-b40445b55c734af0bf66bbab2ed5e469' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s1_associate_user_with_existing_company_account.py::test_it_65_r5_s1_associate_user_with_existing_company_account[owner] - AssertionError: Repository 'uad-customer-test-it64-0fea88fcc3994cb6bb66505833040a9a' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s1_associate_user_with_existing_company_account.py::test_it_65_r5_s1_associate_user_with_existing_company_account[billing administrator] - AssertionError: Repository 'uad-customer-test-it64-51e5f3269ac24c9292b09e94598a6b42' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s1_associate_user_with_existing_company_account.py::test_it_65_r5_s1_associate_user_with_existing_company_account[validator] - AssertionError: Repository 'uad-customer-test-it64-0671cadeca394ce7893cf2e90ed7ce33' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s1_associate_user_with_existing_company_account.py::test_it_65_r5_s1_associate_user_with_existing_company_account[reviewer] - AssertionError: Repository 'uad-customer-test-it64-40652aee0b804d3ab05664475430fb90' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s2_do_not_infer_company_membership_from_email_domain.py::test_it_65_r5_s2_do_not_infer_company_membership_from_email_domain[absent] - AssertionError: Repository 'uad-customer-test-it64-5776bb351f944d829fa7329c961dd366' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s2_do_not_infer_company_membership_from_email_domain.py::test_it_65_r5_s2_do_not_infer_company_membership_from_email_domain[inactive] - AssertionError: Repository 'uad-customer-test-it64-a80972a3a0fa4919b85452a7732ba010' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s3_remove_users_company_membership.py::test_it_65_r5_s3_remove_users_company_membership[no-other-role] - AssertionError: Repository 'uad-customer-test-it64-2bf40b66745d45b6969e2553df2cb59e' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s3_remove_users_company_membership.py::test_it_65_r5_s3_remove_users_company_membership[retains-validator-role] - AssertionError: Repository 'uad-customer-test-it64-f4219a992dff4925af20dce03a6ef1cb' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s4_prevent_removal_of_last_active_owner.py::test_it_65_r5_s4_prevent_removal_of_last_active_owner[remove] - AssertionError: Repository 'uad-customer-test-it64-b0be0434879c4ab8bf4c302ba97db827' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r5_s4_prevent_removal_of_last_active_owner.py::test_it_65_r5_s4_prevent_removal_of_last_active_owner[demote] - AssertionError: Repository 'uad-customer-test-it64-3c65d378840f4f96b41ec97daeef7fd6' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r6_s1_close_account_with_no_outstanding_obligations.py::test_it_65_r6_s1_close_account_with_no_outstanding_obligations - AssertionError: Repository 'uad-customer-test-it64-e64053174b7d41e68c9c5546539fbe67' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[credits] - AssertionError: Repository 'uad-customer-test-it64-4ffcf3be4d3e443293050e908deb35cf' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[work-in-progress] - AssertionError: Repository 'uad-customer-test-it64-a3a36efab0624d86ae2064f25baa4ef8' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[pending-purchase] - AssertionError: Repository 'uad-customer-test-it64-fc98a6e7594b400db3b72a8d91ed47fb' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[payment-obligations] - AssertionError: Repository 'uad-customer-test-it64-6239c3330f6c466a979d3efdf432ed4a' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed.py::test_it_65_r6_s2_explain_why_account_cannot_yet_be_closed[all-blockers] - AssertionError: Repository 'uad-customer-test-it64-e1b034aadd64404da5cbfb6ef8b65280' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r6_s3_reject_closure_by_user_without_owner_permission.py::test_it_65_r6_s3_reject_closure_by_user_without_owner_permission - AssertionError: Repository 'uad-customer-test-it64-1f202125156c48aeb90c6054203b78cb' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_65_r6_s4_repeat_account_closure_request.py::test_it_65_r6_s4_repeat_account_closure_request - AssertionError: Repository 'uad-customer-test-it64-34567544eedd4cce8ef7e1f3ed9ccf6b' is not ready. Cannot connect to the configured server http://localhost:7200.
    FAILED tests/test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result.py::test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result - AssertionError: SETUP: this scenario requires an existing development credit.
    FAILED tests/test_it_66_r1_s1_reach_account_validation_after_sign_in.py::test_it_66_r1_s1_reach_account_validation_after_sign_in - playwright._impl._errors.Error: It looks like you are using Playwright Sync API inside the asyncio loop.
    FAILED tests/test_it_66_r1_s2_preserve_demo_entry_behavior.py::test_it_66_r1_s2_preserve_demo_entry_behavior - playwright._impl._errors.Error: It looks like you are using Playwright Sync API inside the asyncio loop.
    FAILED tests/test_it_66_r1_s3_require_sign_in_before_creating_account_owned_cycle.py::test_it_66_r1_s3_require_sign_in_before_creating_account_owned_cycle - playwright._impl._errors.Error: It looks like you are using Playwright Sync API inside the asyncio loop.
    FAILED tests/test_it_66_r1_s4_reject_cycle_request_without_account_authorization.py::test_it_66_r1_s4_reject_cycle_request_without_account_authorization - playwright._impl._errors.Error: It looks like you are using Playwright Sync API inside the asyncio loop.
    FAILED tests/test_it_75_r1_s1_open_signed_out_return_page_without_authentication.py::test_it_75_r1_s1_open_signed_out_return_page_without_authentication - playwright._impl._errors.Error: It looks like you are using Playwright Sync API inside the asyncio loop.
    FAILED tests/test_it_75_r2_s1_sign_out_from_customer_account_page.py::test_it_75_r2_s1_sign_out_from_customer_account_page - playwright._impl._errors.Error: It looks like you are using Playwright Sync API inside the asyncio loop.
    FAILED tests/test_it_75_r2_s4_repeat_sign_out_without_valid_local_session.py::test_it_75_r2_s4_repeat_sign_out_without_valid_local_session - playwright._impl._errors.Error: It looks like you are using Playwright Sync API inside the asyncio loop.
    FAILED tests/test_rdf_projection_failure_reporting.py::test_rdf_projection_failure_is_recorded_and_stops_the_pipeline - KeyError: 'stages'
    FAILED tests/test_validation_pipeline_api.py::test_pipeline_runs_selected_stage_from_one_uploaded_appraisal - KeyError: 'pipeline'
    ERROR tests/test_it_64_r1_s1_persist_and_retrieve_conforming_customer_dataset.py::test_it_64_r1_s1_persist_and_retrieve_conforming_customer_dataset - AssertionError: Repository 'uad-customer-test-it64-a35f7c1c873c46afba8c5674b14b9dde' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r1_s2_retrieve_committed_data_after_reconnecting.py::test_it_64_r1_s2_retrieve_committed_data_after_reconnecting - AssertionError: Repository 'uad-customer-test-it64-dca2c3442887409f8e7f7c473ac9beba' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r2_s1_accept_conforming_customer_change.py::test_it_64_r2_s1_accept_conforming_customer_change - AssertionError: Repository 'uad-customer-test-it64-67afd0add0f044b89db72e119a5dd656' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r2_s2_reject_nonconforming_customer_change.py::test_it_64_r2_s2_reject_nonconforming_customer_change - AssertionError: Repository 'uad-customer-test-it64-061c8510b60941e4b0e4384d884d41b1' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r2_s3_report_actionable_shacl_validation_failure.py::test_it_64_r2_s3_report_actionable_shacl_validation_failure - AssertionError: Repository 'uad-customer-test-it64-a11d537656fb4b4c8bbc0ca9046d844b' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r2_s4_reject_deletion_invalidating_customer_relationships.py::test_it_64_r2_s4_reject_deletion_invalidating_customer_relationships - AssertionError: Repository 'uad-customer-test-it64-f496bb11740c429d9d0c266a44a2b815' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r3_s1_commit_related_resources_together.py::test_it_64_r3_s1_commit_related_resources_together - AssertionError: Repository 'uad-customer-test-it64-fc58e46a07854629b8d3880287acc1dc' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r3_s2_roll_back_all_changes_when_one_resource_is_invalid.py::test_it_64_r3_s2_roll_back_all_changes_when_one_resource_is_invalid - AssertionError: Repository 'uad-customer-test-it64-14e7232eb1aa432e848f0bb1107afbbc' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r5_s1_record_actor_and_validation_version_for_committed_change.py::test_it_64_r5_s1_record_actor_and_validation_version_for_committed_change - AssertionError: Repository 'uad-customer-test-it64-4847440c8e544dd0a735ae8a481a061d' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r5_s2_reject_change_without_attributable_actor.py::test_it_64_r5_s2_reject_change_without_attributable_actor - AssertionError: Repository 'uad-customer-test-it64-ca0d19bacebb464d9684f3e7758d7b4c' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r6_s2_reject_incompatible_shape_version.py::test_it_64_r6_s2_reject_incompatible_shape_version - AssertionError: Repository 'uad-customer-test-it64-aba6ceacc5d846c0a8f86733274f689b' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_64_r7_s2_report_uncertain_commit_outcome.py::test_it_64_r7_s2_report_uncertain_commit_outcome - AssertionError: Repository 'uad-customer-test-it64-62993092db5947cb96d07c16c4b357a6' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_65_r2_s2_record_required_information_for_solo_customer_account.py::test_it_65_r2_s2_record_required_information_for_solo_customer_account[optional-omitted] - AssertionError: Repository 'uad-customer-test-it64-1ac0284c081449dcab158bc4053a1b4e' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_65_r2_s2_record_required_information_for_solo_customer_account.py::test_it_65_r2_s2_record_required_information_for_solo_customer_account[optional-supplied] - AssertionError: Repository 'uad-customer-test-it64-8ffdec92ebf1414ba666e2f5213deb83' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_65_r2_s3_record_required_information_for_company_customer_account.py::test_it_65_r2_s3_record_required_information_for_company_customer_account[optional-omitted] - AssertionError: Repository 'uad-customer-test-it64-6fec8481503140abb4cb1d9a721568fe' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_65_r2_s3_record_required_information_for_company_customer_account.py::test_it_65_r2_s3_record_required_information_for_company_customer_account[optional-supplied] - AssertionError: Repository 'uad-customer-test-it64-3ec5159dcf39486dad3a905663edd353' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_65_r2_s6_roll_back_incomplete_account_creation.py::test_it_65_r2_s6_roll_back_incomplete_account_creation[solo] - AssertionError: Repository 'uad-customer-test-it64-e9d7a75298cc4def822ec6ff730f9bb2' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_65_r2_s6_roll_back_incomplete_account_creation.py::test_it_65_r2_s6_roll_back_incomplete_account_creation[company] - AssertionError: Repository 'uad-customer-test-it64-37b7e0a018634a2ba1528189c159c5e8' is not ready. Cannot connect to the configured server http://localhost:7200.
    ERROR tests/test_it_65_r3_s3_reject_access_to_unrelated_customer_account.py::test_it_65_r3_s3_reject_access_to_unrelated_customer_account - AssertionError: Repository 'uad-customer-test-it64-5a47703d6b674a01bddb68f30620b3ce' is not ready. Cannot connect to the configured server http://localhost:7200.
