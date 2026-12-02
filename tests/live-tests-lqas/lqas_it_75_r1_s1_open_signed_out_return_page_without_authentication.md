# Live QA Script — IT-75R1S1

Scenario: Open the signed-out return page without authentication.

Status: Passed.
Date: 2026-11-1 

## Purpose

Verify that a visitor can open UAD's public signed-out return page without
signing in.

The page must identify UAD, offer Sign in and Home links, and disclose no
previous user's identity or customer-account information.

Opening this page directly must not claim that a session was terminated.

This scenario does not perform logout or prove that a WorkOS session ended.

## Matching automated test

C:\Users\grego\projects\uad-3-6-validation\tests\test_it_75_r1_s1_open_signed_out_return_page_without_authentication.py

## Expected local addresses

| Purpose                       | Address                          |
|-------------------------------|----------------------------------|
| UAD home                      | http://localhost:4000/           |
| Public signed-out return page | http://localhost:4000/signed-out |
| Sign-in entry                 | http://localhost:4000/login      |

The automated test uses http://localhost:4000 unless UAD_IT75_BASE_URL
specifies another address.

For a different deployment, use that deployment's actual address consistently.

## Credentials

No credentials are required for this scenario.

Do not sign in to UAD or WorkOS during this test.
Do not enter a password or request an email verification code.

## Execution record

| Item | Record |
| --- | --- |
| Date, time, and timezone | |
| Tester | |
| Application Git commit, if known | |
| Running application address | |
| Browser | |
| Manual result | NOT RUN / GREEN / RED / BLOCKED |
| Automated result | NOT RUN / PASSED / FAILED / BLOCKED |
| Evidence reference | |
| Diagnostic and next action | |

Do not record passwords, cookies, authentication codes, or session URLs.

## Prerequisites

1. The UAD server is running.
2. The server terminal shows that application startup completed.
3. The browser can reach the running application's address.
4. You can create a fresh private or incognito browser session.

If the server is unavailable, record BLOCKED.
An unavailable server is not evidence that the signed-out page is defective.

## A. Start the server if necessary

If the server is already running at the expected address, leave it running.

Otherwise, in terminal 2, run:

```bat
cd /d C:\Users\grego\projects\uad-3-6-validation
.venv\Scripts\python.exe -B utilities\customer-validation\run_server.py