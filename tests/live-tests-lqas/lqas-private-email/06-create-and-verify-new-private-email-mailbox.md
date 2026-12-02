# LQAS-EMAIL-06 — Create and Verify a New Private Email Mailbox

Scenario: Create a new mailbox, save its credential, and verify that its
owner can sign in, receive external email, and send a reply.

Status: NOT RUN.

## Purpose

Establish a working email mailbox with:

- The intended email address.
- A known owner.
- A securely stored password.
- Verified browser access.
- Verified external incoming and outgoing email.

This script creates an independent mailbox, not an alias or forwarding address.

Creating the mailbox does not create a UAD user or a WorkOS account.

## Scope

This procedure assumes an existing Namecheap Private Email subscription
for the intended domain.

For a new domain or a domain whose email routing is not configured,
complete the provider's domain setup separately before expecting delivery.

Do not change an existing domain's email routing as an incidental step
in creating a mailbox.

## Credentials used

| Credential                         | Purpose                                           |
|------------------------------------|---------------------------------------------------|
| Namecheap administrator credential | Create the mailbox under the correct subscription |
| New mailbox password               | Sign in to the new mailbox                        |
| mSecure unlock credential          | Save and retrieve the mailbox password            |

These credentials serve different purposes.

Do not reuse the administrator password as the new mailbox password.

## Execution record

| Item                               | Record                          |
|------------------------------------|---------------------------------|
| Date, time, and timezone           |                                 |
| Tester                             |                                 |
| Mailbox owner                      |                                 |
| Intended email address             |                                 |
| Purpose of mailbox                 |                                 |
| Domain                             |                                 |
| Namecheap subscription             |                                 |
| Allocated storage                  |                                 |
| mSecure record title               |                                 |
| External test mailbox              |                                 |
| Creation result                    | NOT RUN / GREEN / RED / BLOCKED |
| Fresh-login result                 | NOT RUN / GREEN / RED / BLOCKED |
| Incoming-email result              | NOT RUN / GREEN / RED / BLOCKED |
| Outgoing-email result              | NOT RUN / GREEN / RED / BLOCKED |
| Overall result                     | NOT RUN / GREEN / RED / BLOCKED |
| Evidence reference and next action |                                 |

Never record passwords, authentication codes, recovery codes, cookies,
or password-reset links in this document.

## A. Decide what address to create

1. Agree on the mailbox owner and purpose.
2. Write the complete intended email address.
3. Check spelling carefully.
4. Confirm the domain is the intended domain.
5. Confirm an independent mailbox is needed.

Example only:

new-user@dynamicontology.com

Do not create that example address unless it is the intended address.

If messages only need to arrive in an existing mailbox, an alias may
be more appropriate. Stop and resolve that choice before proceeding.

### Expected result

The owner, purpose, full address, and need for an independent mailbox
are established.

## B. Check the subscription and existing addresses

1. Open https://www.namecheap.com/ in a browser.
2. Sign in using the administrator account that owns the subscription.
3. Open the account Dashboard.
4. Select Private Email.
5. Select Manage beside the intended domain.
6. Confirm the displayed domain before making changes.
7. Check whether the proposed address already exists as a mailbox,
   alias, or forwarding address.
8. Check that capacity is available for another mailbox.

If the address already exists, stop and investigate its owner and purpose.
Do not overwrite it, reset its password, or delete it as part of this script.

If the page offers Buy Mailbox instead of Create Mailbox, additional
capacity is needed. Record BLOCKED until the owner authorizes and
completes any purchase.

### Expected result

The correct subscription is open, the intended address is available,
and a mailbox slot is available.

## C. Prepare the password record

1. Open mSecure.
2. Create a record with a clear title:

   Private Email — FULL-EMAIL-ADDRESS — webmail

3. Enter the full intended email address as the username.
4. Enter this website:

   https://privateemail.com/

5. Generate a strong, unique password that meets the creation form's
   current requirements.
6. Store it in the record's protected password field.
7. Mark the record as:

   Pending mailbox creation — not yet verified

8. Save the record.
9. Reopen it and confirm its non-secret details.

Do not place the password in the title, ordinary notes, screenshots,
source files, or this document.

### Expected result

The intended credential is stored securely before mailbox creation,
and its verification status is clearly pending.

## D. Create the mailbox

1. On the correct subscription page, select Create Mailbox.
2. Enter the mailbox name.
3. Check the complete resulting address, including its domain.
4. Supply the password saved in section C.
5. Set the intended mailbox storage allocation.
6. Review the address and storage.
7. Select Save changes.
8. Record the success message or non-secret error.
9. Reload the subscription page and confirm the mailbox appears once
   in the mailbox list with the intended address.

The provider's documented creation path is described here:

[Namecheap — Create a Private Email mailbox](https://www.namecheap.com/support/knowledgebase/article.aspx/1049/2215/how-to-create-namecheap-private-email-mailbox/)

If the interface differs, establish the correct controls before submitting.

If submission times out or its outcome is unclear, inspect the mailbox
list before attempting creation again.

### Expected result

The provider confirms creation, and the new mailbox remains visible
after the administration page is reloaded.

A creation message alone does not prove that login or delivery works.

## E. Verify a fresh mailbox login

1. Finish work in existing private or incognito windows and close them.
2. Open a new private or incognito browser window.
3. Visit:

   https://privateemail.com/

4. Retrieve the new mailbox credential from mSecure.
5. Sign in with the full email address and saved password.
6. Complete any required first-login or second authentication step.
7. Verify that the displayed mailbox address is the new address.
8. Confirm the mailbox opens without an authentication error.

Do not use an administrator's already-authenticated Open Webmail action
as the only password test. This check must exercise the saved credential.

If the mailbox opens without requesting credentials, establish a fresh
session before claiming the password was verified.

### Expected result

A fresh sign-in using the saved mSecure credential opens the intended mailbox.

An empty inbox is normal for a new mailbox and is not a failure.

If login fails, record the exact non-secret error. Do not repeatedly
guess passwords or immediately delete and recreate the mailbox.

## F. Verify external incoming email

Use a separate mailbox at another provider that you control, or whose
owner has agreed to participate.

1. From that external mailbox, send a harmless message to the exact new address.
2. Use a unique subject, for example:

   LQAS NEW MAILBOX — YYYY-MM-DD — 01

3. Record the sending time and timezone.
4. In the new Private Email mailbox, check Inbox and Spam/Junk.
5. Confirm the message arrives.
6. Record the arrival time and folder.
7. Confirm the recipient address is the intended new address.

Use five minutes as an initial observation window.
This is a test window, not a guaranteed delivery time.

If the message does not arrive, record:

“Not received within the five-minute observation window.”

Inspect any sender failure notice and record its non-secret explanation.

### Expected result

The message sent from another provider is received in the new mailbox.

A message received only in Spam/Junk demonstrates delivery, but record
its placement and investigate before relying on the mailbox for time-sensitive mail.

A message exchanged only within the same domain is not sufficient
evidence of external incoming delivery.

## G. Verify external outgoing email

1. Reply to the received test message from the new Private Email mailbox.
2. Confirm the From address is the new mailbox address.
3. Send the reply.
4. Record the sending time.
5. Check the external recipient mailbox, including Spam/Junk.
6. Confirm the reply arrives.
7. Record its arrival time, folder, and displayed sender address.

### Expected result

The external mailbox receives the reply from the intended new address.

A message in Private Email's Sent folder is not sufficient evidence
that the recipient received it.

## H. Finalize the password record and handoff

1. In mSecure, change the record's status from pending to verified.
2. Record the verification date without adding any secrets to ordinary notes.
3. Save and reopen the record.
4. Confirm its username, website, and purpose remain correct.
5. Confirm the mailbox owner knows how to retrieve the credential securely.
6. If the owner is a different person, have that owner verify access through
   the agreed secure credential-sharing process.
7. Sign out of webmail and the administrator account when finished.
8. Lock mSecure.

Do not send the password in an ordinary email or paste it into a test report.

If the owner's access has not been verified, record that handoff as pending.

## I. Optional follow-up checks

### Email applications

If Outlook, a phone, or another application will use the mailbox, continue with:

04-manage-mail-app-passwords.md

Do not assume a successful browser login proves the application is configured.

### UAD or another application

If the address will receive application verification messages, continue with:

05-verify-delivery-and-diagnose-missing-email.md

Ordinary external email delivery does not prove that a particular
application's message will arrive.

A new mailbox also does not replace the identity expected by an existing
UAD test fixture. Use the test's prepared identity unless account setup
and linkage are being changed as a separate task.

## Failure classification

| Observation                                               | Classification                  | Next action                                       |
|-----------------------------------------------------------|---------------------------------|---------------------------------------------------|
| Administrator cannot access the subscription              | BLOCKED                         | Establish the correct owner and access            |
| No mailbox slot is available                              | BLOCKED                         | Obtain authorized capacity                        |
| Address already exists                                    | BLOCKED for new creation        | Investigate existing ownership and address type   |
| Creation form rejects the request                         | RED                             | Record the error and correct the identified cause |
| Creation result is uncertain                              | BLOCKED pending inspection      | Reload the mailbox list before retrying           |
| Saved credential fails fresh login                        | RED                             | Verify address and stored credential              |
| Login works but incoming email is absent                  | Delivery RED                    | Inspect sender notice, folders, and domain setup  |
| Reply is sent but not received externally                 | Delivery RED                    | Inspect delivery evidence                         |
| External round trip works but application email is absent | Application delivery unresolved | Investigate that                                  |