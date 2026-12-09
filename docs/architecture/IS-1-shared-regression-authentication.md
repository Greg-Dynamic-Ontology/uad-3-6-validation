# IS-1 shared regression authentication

Complete replacement files, prepared from the current local repository.
The project repository was not edited. Copy the files to matching relative
paths only after reviewing them. Keep the existing IS-1R1S1 live test unchanged.

## Behavior

- IT-66R1S1 runs first and retains every sign-in/link/callback assertion.
  It saves the genuinely verified session in memory.
- IT-66BR2S1, IT-66R1S4, and IT-66R2S2 open fresh contexts from independent
  authentication snapshots. They verify current account identity before work.
- IT-75R2S1 runs last. Its real callback, logout, origin protection, database
  checks, and both WorkOS dashboard confirmation prompts remain intact.
  Provider authentication state is available for silent sign-in. Whether the
  provider completes this callback silently MUST be verified in the live run.
  If WorkOS requests another manual verification while the session was valid,
  IS-1 is not yet complete; do not call that run compliant merely because the
  five historical tests pass.
- No callback evidence is fabricated or copied into the logout test.
- A genuinely expired session may require sign-in again. HTTP 403/503 and
  other account errors are not treated as reasons to request a new login.
- Cached data excludes application local storage and test-created application
  cookies. It retains the real wos_session cookie and configured provider state.
- Logout clears the cache even when a later assertion fails. Session fixture
  teardown also clears it. State is never serialized to disk.
- The runner now requires Phase 1 exit code zero before starting Phase 2.
  Existing RDF partition coverage, fingerprint, and duplicate checks remain.

## Verification limits

The original assert/expect/_require/_confirm statement start lines were checked
against all five source tests: all remain. Ordinary hosted-login setup was
centralized in the helper; no validation, authorization, persistence, or logout
assertion was removed. Complete live verification has not been run here.
The local Python executable could not be launched because access was denied.

Five new unattended support tests verify copying, state filtering, error handling,
teardown, and order preservation. Their synthetic data are only unit-test inputs;
they do not stand in for WorkOS evidence.

## Run in Local (3), from the project root

First run the focused support tests:

    set "UAD_IS1_RUN_LIVE="
    .venv\Scripts\python.exe -B -m pytest tests\test_is_1_shared_auth_support.py -vv --tb=long -p no:cacheprovider

Then run a NEW Phase 1. Existing partition fingerprints are stale after these edits:

    run-regression-phase-1.bat

After Phase 1 is GREEN, replenish the two development credits:

    run-app-add-2-credits.bat

Then run Phase 2 in ONE pytest session through the existing runner:

    run-regression-phase-2.bat

Do not edit files between phases. Keep the application and GraphDB running.
The account-entry test requests the initial manual sign-in. The final sign-out
test retains SESSION IDENTIFIED and SESSION ENDED; these are evidence confirmations,
not extra authentication. It consumes/revokes its actual provider session.

The existing standalone IS-1 live probe remains available. It runs in a separate
process, needs its own initial sign-in, and is not evidence that the older tests
are integrated. Replenish credits before running it if Phase 2 consumed them.

## Files

- regression_phase_runner.py
- tests/conftest.py
- tests/it64_live_auth.py
- tests/test_it_66_r1_s1_reach_account_validation_after_sign_in.py
- tests/test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result.py
- tests/test_it_66_r1_s4_reject_cycle_request_without_account_authorization.py
- tests/test_it_66_r2_s2_close_new_cycle_on_first_passing_result.py
- tests/test_it_75_r2_s1_sign_out_from_customer_account_page.py
- tests/test_is_1_shared_auth_support.py (new)