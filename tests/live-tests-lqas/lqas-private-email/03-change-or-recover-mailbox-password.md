# LQAS-EMAIL-03 — Change or recover a mailbox password

Scenario: **Replace the intended mailbox password and prove the saved replacement works.**

Status: **NOT RUN.** Run only when the owner intends to replace this mailbox password.

## Execution record

| Item | Record |
| --- | --- |
| Date, time and timezone | |
| Tester and mailbox owner | |
| Target mailbox / service | |
| Browser or mail app and device | |
| Result | NOT RUN / GREEN / RED / BLOCKED / NOT APPLICABLE |
| Expected result / observed result | |
| Evidence reference, error text and next action | |

Record only non-secret evidence. Never include passwords, verification codes,
recovery codes, password-reset links, cookies or screenshots of revealed secrets.
A saved setting is not a verified login. A successful login is not proof of mail delivery.

## Prerequisites

Script 01 is complete. You can sign in to the owning Namecheap administrator
account and unlock mSecure. Record whether this is a planned change or recovery
from a forgotten/rejected password. A working mailbox password is not required
for the administrator recovery route.

If administrator access is unavailable, record BLOCKED. Do not delete and recreate
the mailbox. Do not reset other accounts to work around the missing access.

## A. Prepare

1. Record the selected mailbox and every mail app/device using it.
2. Arrange a short interruption with its owner.
3. Create a strong, unique replacement using the password manager, satisfying
   the form's current requirements. Store it securely as a pending replacement
   before submission; do not overwrite the known current value prematurely.
4. Sign out of webmail and disconnect mail clients before the administrator reset.

## B. Replace the mailbox credential

1. Sign in to Namecheap. Choose **Private Email**, then **Manage** for the
   correct subscription.
2. Locate the exact mailbox. Its mailbox actions include **Change Password**
   under the **Edit storage** menu in the documented interface.
3. Enter and confirm the replacement. If requested, supply the Namecheap
   administrator password to authorize the change.
4. Save. Record success or the non-secret error. Do not record entered values.

These steps follow the
[Namecheap password-change guide](https://www.namecheap.com/support/knowledgebase/article.aspx/1053/2215/how-to-change-namecheap-private-email-password/).

## C. Verify and finish

1. Run script 02 in a fresh private window using the pending replacement.
2. After successful login, mark that value as the current webmail credential in
   mSecure. Save, reopen the record, and repeat a fresh login using that record.
3. Confirm existing messages remain accessible. Do not remove messages or folders.
4. If the old webmail password is known, make one fresh webmail login attempt with
   it. It must be rejected. Do not repeat the attempt.
5. If the old password is unknown, record that negative check as NOT APPLICABLE;
   do not invent a value or claim it was tested.
6. Run scripts 04 and 05 as applicable. Track their results separately.

## Failure handling

If submission fails, retain the pending value only in mSecure until you establish
which credential works. If submission succeeds but login fails, keep both values
securely labeled and investigate; do not repeatedly reset the mailbox.
Record any unresolved client access separately from webmail access.

## Acceptance

GREEN: replacement saved at the provider, saved mSecure value verified through
fresh login, existing mail accessible, and known old webmail credential rejected.
Unknown old credential: record the untested check explicitly.

RED: replacement rejected, stored replacement differs, or known old webmail
credential still works. BLOCKED: administrator access or verification is unavailable.

Changing a webmail password alone does not prove mail-app credentials or existing
sessions have been revoked. Script 04 covers mail-app credentials.

