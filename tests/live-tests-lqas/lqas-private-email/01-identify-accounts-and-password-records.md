# LQAS-EMAIL-01 — Identify accounts and password records

Scenario: **Find the correct credential without confusing mailbox, administrator and UAD access.**

Status: **NOT RUN.**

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

The mailbox owner is available, and you can unlock mSecure through your normal process.
Do not reset anything during this script.

## Steps

1. Record the exact email address being tested.
2. Open [Private Email](https://privateemail.com/) in a browser.
   Record the website address, not a session or reset link.
3. Identify the Namecheap account that owns the relevant subscription.
   If unknown, record BLOCKED rather than guessing another account.
4. In the administrator's mailbox listing, establish whether this address is a
   mailbox, alias, or forwarding address. For an alias, identify the destination
   mailbox and test that mailbox's credentials.
5. In mSecure, search for the exact address. Inspect record titles, login names,
   website fields and purpose without revealing passwords in screenshots.
6. Keep the Namecheap administrator, webmail, each mail app, and UAD credentials
   clearly labeled. Use the suggested titles in the guide if useful.
7. For a missing record, create one only from a known credential or the outcome
   of an authorized reset. Do not label an untested guess “current.”
8. Save any record-label edits, leave the record, and reopen it to verify the
   non-secret details persisted. Password verification belongs in script 02.
9. List the apps/devices that use this mailbox and where each credential is kept.

## Inventory — no passwords

| Address / service | Mailbox, alias or other login | Owner | Login website / app | mSecure record title | Last verified date |
| --- | --- | --- | --- | --- | --- |
| | | | | | |

## Acceptance

GREEN: ownership, address type, login destination and password-record purpose are
clear; records can be reopened. This does not yet establish that their passwords work.

RED: a record is mislabeled or points to the wrong account.
BLOCKED: ownership or access to the password manager cannot be established.

## Reference

mSecure documents record creation and editing in its
[Windows guide](https://support.msecure.com/en/support/solutions/articles/36000071313-getting-started-with-msecure-for-windows).

