# LQAS — IT-75R2S1: Sign out from the customer-account page

## Purpose

Verify that a signed-in customer can sign out from the customer-account page,
that the local session is cleared, and that the corresponding WorkOS session
is ended, without changing the customer's account data.

This is an automated test with two manual WorkOS verification checkpoints.
The operator completes real sign-in and supplies those confirmations.
The test performs the sign-out action and application assertions.

## Terminal and browser assignments

| Location                 | Purpose                                          | Operator instruction                                                                     |
|--------------------------|--------------------------------------------------|------------------------------------------------------------------------------------------|
| Local                    | Running UAD server on port 4000                  | Leave it running throughout the test.                                                    |
| Local (2)                | GraphDB was launched here                        | No commands are required here for this scenario. Leave the existing environment running. |
| Local (3)                | Pytest runner and manual confirmation prompts    | Run the test and enter both confirmation phrases here.                                   |
| Browser opened by pytest | Customer sign-in and automated sign-out          | Complete sign-in, then let pytest control it. Do not close it.                           |
| Regular browser          | WorkOS administrative dashboard and PrivateEmail | Inspect the test user's session and obtain a verification code if required.              |

Do not confuse the browser opened by pytest with an already-open UAD tab.
Signing in through an existing UAD tab does not sign in the test browser.

## Credential sets

These numbers retain the credential-source numbering used by this project.

| Credential set                                    | Source                                               | Value or purpose                                          | Where used                                                           |
|---------------------------------------------------|------------------------------------------------------|-----------------------------------------------------------|----------------------------------------------------------------------|
| 1                                                 | mSecure → WorkOS - UAD 3.6                           | WORKOS_CLIENT_ID                                          | Local, at the server's Client ID prompt, if starting the server      |
| 2                                                 | mSecure → WorkOS - UAD 3.6                           | WORKOS_API_KEY                                            | Local, at the server's hidden API-key prompt, if starting the server |
| 3                                                 | mSecure → WorkOS Dynamic-Ontology Email Personas     | developer@dynamicontology.com and that persona's password | Browser opened by pytest                                             |
| 4                                                 | PrivateEmail inbox for developer@dynamicontology.com | Newest sign-in verification code, if requested            | Browser opened by pytest                                             |
| Dashboard administration — separate from sets 1–4 | mSecure → WorkOS - greg.alvord@gmail.com             | WorkOS dashboard login                                    | Regular browser                                                      |

Copy credentials directly from their sources to the appropriate prompts.
Do not put secret values in this file, terminal commands, screenshots, or
test evidence.

The Client ID and API key must belong to the same WorkOS environment.
Use that environment when inspecting the test user's sessions.

## Preconditions

1. UAD is running at http://localhost:4000 in Local.
2. The server has been restarted after saving any application implementation
   changes.
3. The prepared customer profile and local customer store used by this test
   are available.
4. Credential set 3 identifies the prepared test user.
5. The WorkOS sign-out destination is configured for:
   http://localhost:4000/signed-out
6. The operator can inspect this user's sessions in the WorkOS dashboard.
7. No other test or operator is modifying the prepared customer's data
   during this run.

No report upload or test-credit replenishment is required.

If Local already has the correctly configured server running, leave it
running. Do not launch a second server.

## Run command

In Local (3), run:

```cmd
cd /d C:\Users\grego\projects\uad-3-6-validation
.venv\Scripts\python.exe -B -m pytest tests\test_it_75_r2_s1_sign_out_from_customer_account_page.py --headed -s -vv --tb=long -p no:cacheprovider
```

The `-s` option permits the two terminal confirmation prompts.

## Execution steps

| Step | Where | Operator action | Expected result |
|---|---|---|---|
| 1 | Regular browser | Open the WorkOS dashboard using the dashboard administration credentials. Select the environment matching the local server. | Dashboard is ready for session inspection. |
| 2 | Local (3) | Run the command above. | Pytest collects one test and opens a browser. |
| 3 | Browser opened by pytest | Sign in with credential set 3. Use credential set 4 if verification is requested. Complete sign-in within the announced three-minute window. | Authentication returns to UAD. |
| 4 | Browser opened by pytest | Allow the test to continue automatically. Do not upload a file or click Sign out. | The test opens the prepared customer's account page and checks its user, account, and Sign out action. |
| 5 | Local (3) | Wait for the first confirmation prompt below. | The test pauses before signing out. |
| 6 | Regular browser — WorkOS | Open the test user and inspect its sessions. Identify the newly created active session using creation time and browser details. Keep its detail page open. Do not revoke it. | The specific session for this test is identified. |
| 7 | Local (3) | Type SESSION IDENTIFIED and press Enter. | The test resumes. |
| 8 | Browser opened by pytest | Take no action. Keep the browser open. | The test rejects an untrusted logout request, verifies that the session still works, then clicks Sign out automatically. |
| 9 | Browser opened by pytest | Allow the return navigation to finish. | The test checks the signed-out message, cleared local session, public navigation, and denied access to authenticated account context. |
| 10 | Local (3) | Wait for the second confirmation prompt below. | The test pauses for provider-session verification. |
| 11 | Regular browser — WorkOS | Refresh the SAME session's detail page. Verify that it is ended/revoked rather than active. Do not end it manually. | Provider-side session termination is established. |
| 12 | Local (3) | Only after verification, type SESSION ENDED and press Enter. | The test verifies that the account data is unchanged, finishes, and closes its browser. |
| 13 | Local (3) | Record the final pytest summary. | A successful focused run reports 1 passed. |

## Confirmation prompt 1 — identify the session

The test displays:

> In your separate browser, open WorkOS > Users > this test user > Sessions.
> Confirm the environment matches this server. Identify the active session
> created by this test using its creation time and browser details.
> Keep its detail page open. Do not revoke it manually.
> Type SESSION IDENTIFIED (or anything else to stop):

Enter in Local (3):

```text
SESSION IDENTIFIED
```

Press Enter.

Do not confirm merely because some session is active. Identify the session
created by this test. If you cannot identify it, enter STOP and record the
verification as incomplete.

## Confirmation prompt 2 — verify session termination

The test displays:

> Refresh the SAME WorkOS session's detail page. Confirm it is now ended/revoked,
> not active. Do not end it manually. If the dashboard does not establish this,
> do not confirm. Type SESSION ENDED (or anything else to fail):

Enter in Local (3), only after verifying the result:

```text
SESSION ENDED
```

Press Enter.

If the session remains active or the dashboard does not establish its
termination, enter STOP. Record whether termination failed or could not
be verified. Do not confirm an unobserved result.

## Expected automated checks

The test verifies that:

- Real authentication completed for the prepared user.
- The prepared customer account is selected.
- A visible Sign out action is available.
- An untrusted logout POST is rejected.
- The rejected request leaves the legitimate session usable.
- The browser submits the intended logout POST.
- The browser returns to /signed-out.
- The local WorkOS session cookie is cleared.
- The page displays sign-out completion and offers Sign in and Home.
- The signed-out page does not retain the selected-account or user markers.
- Authenticated account context is no longer available.
- The account data covered by the test's before/after snapshot is unchanged.

The two manual confirmations provide the WorkOS session evidence that
these application assertions alone do not establish.

## Evidence to retain

Record:

| Evidence | Recorded value |
|---|---|
| Run date and time | |
| Operator | |
| WorkOS environment | |
| Prepared test user | developer@dynamicontology.com |
| First confirmation completed | Yes / No |
| Same session confirmed ended | Yes / No / Unable to verify |
| Last completed step | |
| Final pytest result and duration | |
| Failure classification, if applicable | Setup / Application behavior / Manual verification incomplete / Test execution or cleanup |
| Sanitized evidence location | |

Retain the final pytest summary and relevant failure traceback.
Remove credentials, cookies, verification codes, and authentication URL
query strings before sharing evidence.

HTTP 303 from /logout and HTTP 200 from /signed-out alone do not prove
that the WorkOS session ended or that the complete test passed.

## Failure handling

- If sign-in cannot complete, record a setup failure. This does not establish
  a behavioral RED for sign-out.
- If the test browser closes unexpectedly, record the last completed step
  and preserve the full traceback. TargetClosedError alone does not identify
  why the browser closed.
- If the test stops before a confirmation prompt, do not enter its phrase
  at the ordinary command prompt.
- If WorkOS session identity or termination cannot be verified, do not
  supply the corresponding confirmation.
- If an application assertion fails after setup completes, retain its
  exact message for diagnosis.
- Do not manually click Sign out, revoke the session, or close the test
  browser while the test is running.

## Teardown

On a successful run, let pytest close its own browser.

Leave Local and the existing GraphDB environment running if testing will
continue. No credit replenishment, database restoration, or report cleanup
is required for this scenario.

After an unsuccessful run, preserve the evidence first. Once pytest has
finished, close any leftover test browser. If the identified test session
remains active, it may be revoked manually as cleanup; record that action
separately. Manual cleanup must not be counted as successful application
sign-out.

## Acceptance

Mark IT-75R2S1 GREEN only when:

1. Both manual confirmations are supported by observed WorkOS evidence.
2. The automated test finishes with 1 passed.

A setup interruption, unverified session termination, or browser-close error
leaves this scenario unconfirmed.