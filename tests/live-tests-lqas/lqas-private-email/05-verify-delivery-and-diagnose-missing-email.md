# LQAS-EMAIL-05 — Verify delivery and diagnose missing email

Scenario: **Separate mailbox access from ordinary mail delivery and application-generated email.**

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

Script 02 is GREEN. You control a second mailbox at an independent provider,
or its owner agreed to exchange test messages. Use no customer or sensitive content.

## A. Test ordinary external delivery

1. Note the start time and timezone.
2. From the external mailbox, send a harmless unique subject to the exact target.
3. Check the target's Inbox and Spam/Junk folders in Private Email.
4. Record arrival time and folder. If absent after five minutes, record
   “not observed within five minutes”; this is a test window, not a provider guarantee.
5. If the external sender receives a failure notice, retain its non-secret reason
   and delivery time. Do not assume all missing messages bounced.
6. Reply from Private Email. Confirm the external mailbox receives the reply.
7. For mail apps, separately confirm the same messages appear there.

## B. Test the application-generated message

For the UAD sign-in issue, this means a real WorkOS verification message.
It is a separate delivery check from section A.

1. Confirm the application is targeting the same exact address.
2. Request one verification message through the normal sign-in page.
3. Record request time, application environment and displayed outcome.
4. Check the mailbox and spam folders. Do not record the verification code.
5. Inspect the sender application's available email-delivery history.
   Record its timestamp, destination, status and non-secret explanation.
6. If a message arrives, use the current code only in the intended sign-in page.
   Record whether verification completed; do not paste the code into the report.
7. If it does not arrive, compare the sender's evidence with section A.

## Interpret the evidence

| Observation | What is established | Next investigation |
| --- | --- | --- |
| Fresh webmail login fails | Mailbox access is not verified | Address, saved credential, second factor, account/service status |
| Login works, external message absent | Access works; inbound delivery not demonstrated | Sender failure notice, recipient folders/rules, provider support |
| External round trip works, application email absent | Ordinary mail works; application delivery remains unresolved | Sender history, target address, environment and delivery error |
| Sender reports bounce or suppression | Sender recorded a delivery problem | Ask sender support to investigate that event; do not infer current mailbox status from an old event |
| Webmail receives, mail app does not | Delivery to mailbox works | App account, synchronization and app credential |
| Code arrives but application rejects it | Email delivery works | Code age, latest request and application verification flow |

A UAD password does not open Private Email. A Private Email password change is
not evidence that a sender-side delivery block has been removed.

## Support evidence packet

Record recipient, request/send time with timezone, sender service/environment,
safe subject or event reference, exact non-secret delivery error, and the result
of the external round trip. Use cropped/redacted screenshots. Never send passwords
or verification codes to support.

The earlier screenshots showed a WorkOS bounce for developer@dynamicontology.com.
That is historical evidence only. Obtain a new observation before stating the
mailbox is currently inactive or the problem is fixed.

## Acceptance

GREEN for ordinary email: external inbound and outbound messages both observed.
GREEN for application email: requested verification message received and accepted.
Record these separately; a successful ordinary email does not prove WorkOS delivery.

RED: a required delivery or verification check fails within the recorded test window.
BLOCKED: unavailable sender logs, recipient access or application prerequisites prevent diagnosis.

## Finish

Leave account configuration and existing mail unchanged. Test-message removal is
optional and limited to the messages you created. Record unresolved issues and
which service owns the next investigation.

