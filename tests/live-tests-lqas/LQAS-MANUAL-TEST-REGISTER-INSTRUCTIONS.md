# LQAS manual-test register instructions

Use `LQAS-MANUAL-TEST-REGISTER.xlsx` in this folder to record your manual acceptance-test runs.

## Record a test run

1. Find the script filename in column A, headed **LQAS**.
2. Open that script and follow its steps.
3. In that script's row, use the next empty **Date / Result** pair, working from left to right.
4. Enter the run date in **Date**, preferably as `YYYY-MM-DD`, and the observed outcome in **Result** using the definitions below.
5. For another run, use the next empty pair in the same row. Keep previous dates and results.

The workbook has ten **Test Event** groups: B/C, D/E, F/G, H/I, J/K, L/M, N/O, P/Q, R/S, and T/U. Each group contains a Date column followed by a Result column. If all ten groups are used, add another Date / Result pair to the right using the same layout.

Leave both cells blank until a run has an outcome to record. Listing a script does not mean it passed. Do not copy a pytest outcome into the register as a manual acceptance result.

| Result | Meaning |
| --- | --- |
| GREEN | All required manual steps and expected observations passed. |
| RED | Observed behavior or evidence failed a scenario requirement. |
| BLOCKED | A missing prerequisite prevented completing the test. |
| INCOMPLETE | The test started but stopped before all required checks were completed. |
| Blank | No manual execution outcome has been recorded in this Test Event pair. |

For RED, BLOCKED, or INCOMPLETE, keep the failed or stopping step and relevant evidence with your test notes. The workbook does not have separate fields for execution IDs, tester names, build numbers, execution details, or evidence. Do not look for separate Execution history or Latest recorded execution tables.

## Registered scripts

The links below are relative to this instructions file. Each filename matches the corresponding entry in column A of the updated workbook.

| Scenario | Manual test | Script |
| --- | --- | --- |
| IT-66R1S1 | Reach the account validation page after successful sign-in | [lqas_it_66_r1_s1_reach_account_validation_after_sign_in.md](lqas_it_66_r1_s1_reach_account_validation_after_sign_in.md) |
| IT-66R1S2 | Preserve Demo entry behavior for a Demo visitor | [lqas_it_66_r1_s2_preserve_demo_entry_behavior.md](lqas_it_66_r1_s2_preserve_demo_entry_behavior.md) |
| IT-66R1S3 | Require sign-in before creating an account-owned cycle | [lqas_it_66_r1_s3_require_sign_in_before_account_cycle.md](lqas_it_66_r1_s3_require_sign_in_before_account_cycle.md) |
| IT-66R1S4 | Reject a cycle request without account authorization | [lqas_it_66_r1_s4_reject_cycle_without_account_authorization.md](lqas_it_66_r1_s4_reject_cycle_without_account_authorization.md) |
| IT-66BR2S1 | Submit a report and inspect its first actionable result through the browser | [lqas_it_66_r2_s1_submit_report_and_inspect_first_actionable_result.md](lqas_it_66_r2_s1_submit_report_and_inspect_first_actionable_result.md) |
| IT-66R2S2 | Close a new cycle when the first actionable result passes | [lqas_it_66_r2_s2_close_new_cycle_on_first_passing_result.md](lqas_it_66_r2_s2_close_new_cycle_on_first_passing_result.md) |
| IT-75R1S1 | Open the signed-out return page without authentication | [lqas_it_75_r1_s1_open_signed_out_return_page_without_authentication.md](lqas_it_75_r1_s1_open_signed_out_return_page_without_authentication.md) |
| IT-75R1S2 | Configure the WorkOS sign-out destination | [lqas_it_75_r1_s2_configure_workos_sign_out_destination.md](lqas_it_75_r1_s2_configure_workos_sign_out_destination.md) |
| IT-98R1-R7 | Verify live Stripe integration | [lqas_it_98_live_stripe_integration.md](lqas_it_98_live_stripe_integration.md) |

The feature identifies the submission scenario as **IT-66BR2S1**; its existing script filename uses `it_66_r2_s1`. These identify the same scenario and occupy one register row.

## Filename reconciliation

The five older scripts for R1S1, R1S2, R1S3, R1S4, and R2S2 have been renamed from `lqas_it_64_...` to `lqas_it_66_...`, with their scenario labels corrected to IT-66.

The newer IT-66BR2S1 script is the active submission script. The superseded IT-64R2S1 script is retained in `archive/lqas_it_64_r2_s1_submit_report_and_inspect_first_actionable_result.md` for reference and is not a separate active register entry.

Existing fixture paths and utility names containing `it_64` are not scenario labels. They are unchanged unless their actual files have also been renamed. Filename reconciliation does not establish that a script has passed.

## Maintain the register

- Add a new script on its own row, with all Date / Result cells initially blank.
- When a script is renamed, update its column A entry and this script list together.
- Keep one row per active script; do not add a second row for a superseded version.
- Keep earlier recorded outcomes when adding a rerun.
- Keep dates and results blank for scripts that have no recorded manual execution.
