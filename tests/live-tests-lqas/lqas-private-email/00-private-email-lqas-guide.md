# Private Email and Email Accounts — Live QA Script Set

Status: **NOT RUN**. Prepared 2026-11-11.

These are manual acceptance checklists, not automated tests. They use the existing
project spelling **LQAS** (Live QA Script); this is the set requested as “LSQA.”

Scope assumes Namecheap Private Email for dynamicontology.com and mSecure for
password storage, based on our earlier work. Confirm those assumptions in script 01.
These documents do not change accounts, passwords, subscriptions or UAD code.

## Run order

| Script | Purpose | When to run |
| --- | --- | --- |
| [01 — Identify accounts and password records](01-identify-accounts-and-password-records.md) | Establish which login and mailbox are involved | First |
| [02 — Verify mailbox login](02-verify-private-email-login.md) | Prove the saved webmail password works | Before and after a change |
| [03 — Change or recover a mailbox password](03-change-or-recover-mailbox-password.md) | Replace a password and verify the replacement | Only when a change is intended |
| [04 — Manage mail-app passwords](04-manage-mail-app-passwords.md) | Check Outlook, phones and other mail apps separately | If mail apps are used |
| [05 — Verify delivery and diagnose missing messages](05-verify-delivery-and-diagnose-missing-email.md) | Separate mailbox access from delivery problems | After setup or a reported missing message |

Run one mailbox at a time. The addresses previously discussed are candidates,
not a verified list of independent mailboxes:

- developer@dynamicontology.com
- qa@dynamicontology.com
- test-client@dynamicontology.com
- greg@dynamicontology.com

An alias or forwarding address may deliver to another mailbox and may have no
independent password. Establish its type before attempting a reset.

## Different passwords, different jobs

| Credential                | Used for                                | Suggested mSecure record name                   |
|---------------------------|-----------------------------------------|-------------------------------------------------|
| Namecheap administrator   | Subscription and mailbox administration | Namecheap — administrator — USERNAME            |
| Private Email mailbox     | Reading email in webmail                | Private Email — ADDRESS — webmail               |
| Mail-app password         | A particular mail app or device         | Private Email — ADDRESS — APP — DEVICE          |
| UAD / WorkOS sign-in      | Signing in to UAD                       | UAD — ENVIRONMENT — ADDRESS                     |
| mSecure unlock credential | Opening the password manager            | Follow your existing vault recovery arrangement |

The same email address can identify several unrelated logins. Do not copy a
mailbox password into a UAD record simply because the address matches.

## Results and checkpoints

- **GREEN:** the stated acceptance checks were actually observed.
- **RED:** an observed result contradicted the expected behavior.
- **BLOCKED:** access, ownership, recovery or another prerequisite prevents testing.
- **NOT APPLICABLE:** a branch does not apply; record why.
- **NOT RUN:** no execution evidence yet.

Do not deliberately break a working account to obtain RED. Record a failure before
fixing it, then rerun the relevant checks. Label observations separately from
suspected causes. Do not call a whole mailbox GREEN while a required check is blocked.

Use a harmless unique subject for test mail, for example
“LQAS MAIL — 2026-11-11 — developer — 01”. Send only to addresses you control
or whose owners agreed to participate. Leave existing mail intact.

## Scope limits

This set covers password records, mailbox password replacement, mail-app credentials,
and delivery checks. It does not change DNS, close mailboxes, change the Namecheap
administrator password, reset mSecure itself, or bypass UAD email verification.
If administrator or vault recovery is needed, stop and use that service's current
official recovery procedure; do not depend on an inaccessible mailbox as the only recovery path.

The scripts use vendor documentation reviewed on the preparation date. If the UI
does not match, record the difference and stop before making a change on another account.

