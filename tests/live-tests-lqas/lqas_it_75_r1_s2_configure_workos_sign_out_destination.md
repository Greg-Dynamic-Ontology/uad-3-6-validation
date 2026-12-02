# Live QA Script — IT-75R1S2

Scenario: **Configure the WorkOS sign-out destination for the running application.**

Status: **NOT RUN.** This is a manual browser acceptance test, not a pytest module.

## Expected values

- Running UAD address: http://localhost:4000
- Default WorkOS Sign-out URI: http://localhost:4000/signed-out
- Environment: the environment whose Client ID the running UAD server uses.

The sign-out destination is not /logout, /login, or /auth/callback.
Reference: https://workos.com/docs/authkit/sessions#sign-out-uris

## Execution record

| Item | Record |
| --- | --- |
| Date, tester, application commit | |
| WorkOS environment name and ID | |
| Server Client ID matches environment | YES / NO / UNVERIFIED |
| Default Sign-out URI before changes | |
| Default Sign-out URI after save and reload | |
| Browser address after real sign-out | |
| Result | NOT RUN / RED / GREEN / BLOCKED |
| Evidence and diagnostic | |

Do not record passwords, API keys, cookies, verification codes, or callback query strings.

## Prerequisites

1. Keep the UAD server running in terminal 2.
2. Open http://localhost:4000/signed-out and confirm the public UAD page appears.
   This proves the page exists, not that sign-out works.
3. Open https://dashboard.workos.com/ and sign in as the WorkOS administrator.
4. Select the environment matching the Client ID used to start the server.
   If that match cannot be established, record BLOCKED.
5. The final browser check requires a prepared UAD user who can complete real
   sign-in. Missing verification email is a setup blocker.

## A. Establish RED before changing the setting

1. Open the application's Sign-out URI setting. The setup overview labels it
   "Set sign-out URI"; the full application settings group it under Redirects.
2. Record the saved default value, including whether it is absent.
3. Compare it with http://localhost:4000/signed-out.
4. If absent, different, or not the default, record configuration RED and stop
   for the RED checkpoint before applying a fix.
5. If it already matches, continue to section C. Do not force a failure.

A missing dashboard setting is configuration RED, not a Python code defect.

## B. Apply and verify the setting after the RED checkpoint

1. Set the default Sign-out URI to http://localhost:4000/signed-out.
2. Save it.
3. Reload the dashboard page, or leave it and return.
4. Confirm that the saved default still matches exactly.
5. Record the environment and saved value. If it disappears or changes, record RED.

A setup-wizard checkmark alone is not sufficient evidence.

## C. Verify actual browser return

1. In a separate browser session, open UAD and complete real sign-in.
2. Open an authorized customer-account page.
3. Select UAD's visible "Sign out" action.
4. Allow the UAD and WorkOS sign-out flow to complete.
5. Confirm the final browser address is http://localhost:4000/signed-out.
6. Confirm the UAD page offers "Sign in" and "Home".
7. Record the final address, without recording intermediary session URLs.

Do not type the return address yourself: that only retests R1S1.
If the sign-out action or /logout implementation is missing, record
BLOCKED: depends on IT-75R2S1. The setting can be verified, but the whole
scenario is not GREEN until the real browser return is verified.

## Acceptance

- GREEN: correct environment, saved default survives reload, and actual
  UAD/WorkOS sign-out returns to the exact configured address.
- RED: observed setting mismatch, failed save, or wrong return destination.
- BLOCKED: unavailable server/authentication, unverified environment, or
  sign-out flow not yet implemented.

Report partial evidence explicitly, for example:
"Configuration verified; browser return BLOCKED by missing IT-75R2S1."

Do not edit customer accounts, memberships, credits, or validation records.