# LQAS-EMAIL-07 — Change the Private Email Administrator Password

Scenario: Change the password for the Namecheap account that administers
Private Email, save the replacement securely, and verify administrator access.

Status: NOT RUN.

## Which password does this script change?

This script changes the Namecheap administrator account password used
to manage the Private Email subscription.

It does not change an individual mailbox's webmail password.

Before proceeding, confirm that the administrator signs in through
https://www.namecheap.com/ and manages the subscription there.

If your administrator uses a different service or administration portal,
record BLOCKED. This procedure may not apply.

## Purpose

Establish that:

- The correct administrator account is selected.
- The provider accepts the replacement password.
- The replacement is saved in the correct mSecure record.
- A fresh sign-in with that saved password succeeds.
- The administrator can still manage the intended Private Email subscription.
- The former password no longer authenticates.

The Namecheap account may also manage domains or other services.
This is an account-wide password change, not a change limited to one mailbox.

## Execution record

| Item                                | Record                          |
|-------------------------------------|---------------------------------|
| Date, time, and timezone            | 11/11/2026 16:31 MST            |
| Operator                            | Greg                            |
| Administrator account owner         | Greg                            |
| Namecheap username                  | gregalvord                      |
| Private Email domain / subscription | dynamicontology.com             |
| Reason for the password change      | Initialization                  |
| mSecure administrator record title  |                                 |
| Browser and device                  | Chrome/Desktop                  |
| Result                              | NOT RUN / GREEN / RED / BLOCKED |
| Evidence reference                  |                                 |
| Next action                         |                                 |

Never record passwords, authentication codes, recovery codes, reset links,
session cookies, or support PINs in this document.

## Prerequisites

1. The account owner has authorized this password change.
2. The current Namecheap administrator username and password are known.
3. You can unlock mSecure.
4. You can complete the account's second authentication step, if enabled.
5. The account's recovery contact is accessible.
6. Anyone else authorized to use this administrator login knows that
   its password will change.

If the current password is unknown, stop and use the account-recovery
procedure instead. This script covers a signed-in password change.

Do not disable additional authentication to simplify this test.

## A. Confirm the correct administrator account

1. Open https://www.namecheap.com/.
2. Sign in with the current administrator credential.
3. Complete any required second authentication step.
4. Confirm the displayed username belongs to the intended account owner.
5. Open Private Email.
6. Locate the intended domain and subscription.
7. Confirm that you can access its management page.
8. Record the subscription identity and current mailbox count.

Do not edit mailbox settings.

### Expected result

The current credential opens the correct administrator account, which
controls the intended Private Email subscription.

If the subscription is absent, stop and investigate the account selection.
Do not change the password of another account.

## B. Prepare the replacement securely

1. Open the matching mSecure administrator record.
2. Confirm its username and website.
3. Generate a strong, unique replacement password using the password manager.
4. Make sure it meets the requirements displayed by Namecheap.
5. Save it securely as a pending replacement.
6. Keep the existing password available in a protected field until it has
   been used to authorize the change and the replacement is verified.

Suggested current record title:

Namecheap — administrator — USERNAME

Suggested temporary replacement record title, if a separate record is needed:

Namecheap — administrator — USERNAME — pending replacement

Do not place either password in an ordinary note, source file, screenshot,
terminal command, email, or this document.

Do not overwrite a Private Email mailbox or UAD password record.

### Expected result

The replacement is securely stored and clearly distinguished from the
currently active credential.

## C. Change the administrator password

Namecheap documents the following navigation:

1. In the signed-in Namecheap account, select Profile.
2. Select Security.
3. Under Access, find Password and select Edit.
4. Enter the replacement password in both new-password fields.
5. Enter the existing Namecheap password to authorize the change.
6. Submit the form using its save or confirmation control.
7. Record the success message or exact non-secret error.

Source:
[Namecheap account password-change instructions](https://www.namecheap.com/support/knowledgebase/article.aspx/424/43/how-do-i-change-the-password-for-my-account/)

If the interface differs materially, stop and compare it with the official
instructions before changing another setting.

### Expected result

Namecheap accepts the administrator password change.

A success message is not yet proof that the saved replacement works.

## D. Verify the replacement through a fresh sign-in

1. Finish any work in existing private or incognito windows and close them.
2. Open a new private or incognito window.
3. Visit https://www.namecheap.com/.
4. Confirm that a sign-in is required.
5. Retrieve the pending replacement from mSecure.
6. Sign in with the same administrator username and that replacement.
7. Complete the existing second authentication step if requested.
8. Confirm the displayed account identity.

If the browser opens the account without requesting credentials, the test
has not established fresh authentication. Start again in a clean session.

### Expected result

The replacement stored in mSecure authenticates the intended account.

If the replacement fails, preserve the securely stored values and record
the error. Do not repeatedly guess or perform additional password changes.

## E. Confirm Private Email administration still works

In the newly authenticated session:

1. Open Private Email.
2. Open the intended subscription's management page.
3. Confirm the domain matches the execution record.
4. Confirm the existing mailbox list is available.
5. Compare the mailbox count with the value recorded before the change.
6. Confirm that no mailbox was intentionally added, removed, or renamed.

This is a read-only check. Do not submit a mailbox password change.

### Expected result

The new administrator credential provides access to the same subscription
and its existing mailbox list.

The check establishes continued administration access. It is not an
audit of every setting or every service in the Namecheap account.

## F. Make the verified replacement the current mSecure password

1. Update the primary Namecheap administrator record with the verified replacement.
2. Save the record.
3. Leave it and reopen it.
4. Confirm the username, website, and record title.
5. Sign out of the verification session.
6. Close its private browser window.
7. Open a new private window.
8. Sign in again using the primary mSecure record.

Do not rely on a remembered password or a stale browser autofill entry
for this check.

### Expected result

The primary saved record contains the password that actually works.

Record the verification date without recording the password.

## G. Verify rejection of the former password

Perform this check once, after the replacement has been proven to work.

1. Sign out and close the private browser window used for verification.
2. Open a fresh private window.
3. Visit the Namecheap sign-in page.
4. Enter the same administrator username and the former password.
5. Observe the result.

### Expected result

The former password is rejected.

A network error, CAPTCHA, or unrelated access restriction does not prove
the former password was rejected as a credential.

If the outcome is ambiguous, record this check as BLOCKED.
Do not repeat attempts until the account is locked.

If the former password reaches a second authentication step, do not
record it as rejected. Record the observed behavior and investigate.

If it opens the administrator account, record RED.

Close the test window afterward.

## H. Finish the credential update

1. Ensure the primary mSecure record clearly identifies the verified current
   administrator credential.
2. Remove a redundant pending record once the primary record is verified.
3. Do not leave the old password labeled as current.
4. If your password manager retains protected password history, distinguish
   history from the current password.
5. Update any other intentionally maintained password-manager copy.
6. Inform authorized users of the change through the agreed secure process.
7. Sign out of any administrator sessions you opened for this procedure.
8. Lock mSecure.

Do not assume a password change ended every pre-existing browser session,
revoked API keys, or changed any mailbox password. Those outcomes are
not established by this script.

## If the change or verification fails

| Observation                                         | Result  | Next action                                                               |
|-----------------------------------------------------|---------|---------------------------------------------------------------------------|
| Current administrator credential does not work      | BLOCKED | Use the official recovery procedure                                       |
| Wrong account or subscription selected              | BLOCKED | Establish the correct administrator identity                              |
| Replacement rejected by the form                    | RED     | Record and correct the identified requirement                             |
| Change reported successful, replacement login fails | RED     | Check saved value and account identity; use support or recovery if needed |
| Required second authentication method unavailable   | BLOCKED | Restore access to that method                                             |
| New credential works, subscription missing          | RED     | Investigate account identity and access                                   |
| Former password still authenticates                 | RED     | Investigate the ineffective change                                        |
| Service or network unavailable                      | BLOCKED | Restore availability before judging credentials                           |

If submission status is uncertain, check the actual login result before
attempting another change.

Do not delete subscriptions or mailboxes as a recovery measure.

## Acceptance

### GREEN

- The intended account owner authorized the change.
- The replacement was accepted.
- Fresh authentication with the replacement succeeded.
- The primary mSecure record was saved and independently verified.
- The intended Private Email subscription remained accessible.
- The former password was demonstrably rejected.
- Temporary credential records were reconciled.

### RED

An observed result failed an expected password or access check.

Record the specific failed check and its evidence.

### BLOCKED

A prerequisite or ambiguous authentication outcome prevents verification.

Do not report the whole procedure as GREEN while a required check
remains blocked.

## Result summary

| Check                                 | Result | Evidence |
|---------------------------------------|--------|----------|
| Correct administrator account         |        |          |
| Replacement accepted                  |        |          |
| Fresh sign-in with replacement        |        |          |
| Primary mSecure record verified       |        |          |
| Private Email subscription accessible |        |          |
| Existing mailbox count unchanged      |        |          |
| Former password rejected              |        |          |
| Credential records reconciled         |        |          |

Complete this statement:

“The administrator password change is __________.
Fresh access with the current mSecure record is __________.
Private Email administration access is __________.
The former password check is __________.
Remaining work is __________.”

## Scope reminder

This procedure changes the Namecheap administrator credential.

For a mailbox password change, use:

03-change-or-recover-mailbox-password.md

For email application credentials, use:

04-manage-mail-app-passwords.md

## References

[Namecheap account password change](https://www.namecheap.com/support/knowledgebase/article.aspx/424/43/how-do-i-change-the-password-for-my-account/)

[Namecheap forgotten username or password](https://www.namecheap.com/support/knowledgebase/article.aspx/299/44/i-forgot-the-password-username-to-my-namecheap-account-what-should-i-do-now/)

## Changes made during execution

| Change                          | Target             | Date | Operator |
|---------------------------------|--------------------|------|----------|
| Administrator password replaced | Namecheap username |      |          |
| Primary mSecure record updated  | Record title       |      |          |
| Temporary record reconciled     | Record title       |      |          |

Do not enter password values in this table.