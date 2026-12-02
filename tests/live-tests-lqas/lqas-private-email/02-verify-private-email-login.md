# LQAS-EMAIL-02 — Verify Private Email mailbox login

Scenario: **Use the saved mailbox credential to open the intended mailbox.**

Status: **NOT RUN.**

## Execution record

| Item                                           | Record                                           |
|------------------------------------------------|--------------------------------------------------|
| Date, time and timezone                        |                                                  |
| Tester and mailbox owner                       |                                                  |
| Target mailbox / service                       |                                                  |
| Browser or mail app and device                 |                                                  |
| Result                                         | NOT RUN / GREEN / RED / BLOCKED / NOT APPLICABLE |
| Expected result / observed result              |                                                  |
| Evidence reference, error text and next action |                                                  |

Record only non-secret evidence. Never include passwords, verification codes,
recovery codes, password-reset links, cookies or screenshots of revealed secrets.
A saved setting is not a verified login. A successful login is not proof of mail delivery.

## Prerequisites

Script 01 identifies a real mailbox and its mSecure webmail record.
You have any second-factor method required by that mailbox.

## Steps

1. Close existing private/incognito browser windows so the new private session
   does not inherit a prior private login.
2. Open a new private window and visit [Private Email](https://privateemail.com/).
3. Retrieve the mailbox credential from the matching mSecure record.
   Use the full email address as the mailbox login name.
4. Enter the credential only on the expected login page. Complete a second
   authentication step if requested.
5. Confirm the displayed mailbox address is the intended address.
   An already-open inbox from another session is not sufficient evidence.
6. Open one known existing message. Record only that it is accessible, not its contents.
7. Sign out using the visible account action and close the private window.
8. Record the date and result next to the mSecure record title in the execution record.

## If login fails

Record the exact non-secret error and whether it occurred before or after the
second authentication step. Stop repeated guesses.

Check the address, record purpose and service first. If the password is unknown
or stale, use script 03. A service outage, unavailable second factor or locked
account needs separate diagnosis; do not assume every rejection is a wrong password.

## Acceptance

GREEN: a fresh sign-in with the saved credential opens the correct mailbox and
existing mail remains accessible.

RED: the saved credential is rejected or opens the wrong account.
BLOCKED: service, second-factor or ownership prerequisites are unavailable.

## Reference

[Namecheap webmail login guide](https://www.namecheap.com/support/knowledgebase/article.aspx/1054/2178/how-to-log-in-namecheap-private-email-webmail/).

