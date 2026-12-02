# LQAS-EMAIL-04 — Manage mail-app passwords

Scenario: **Keep each mail app working with the correct credential and retire a replaced credential.**

Status: **NOT RUN.** If you use webmail only, record NOT APPLICABLE.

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

## Important distinction

Namecheap currently documents separate webmail and app passwords. After a webmail
password change, an earlier synchronized password can remain valid for mail apps.
Therefore, do not assume a webmail password change disconnects them.

The documented route is webmail **Settings → Launch Security Center → App passwords**.
Create a named password, confirm using the mailbox password, and save the generated
value securely when it is shown. Existing values cannot be displayed again.
Deleting an app-password entry disconnects apps using it. Source:
[Namecheap app-password guide](https://www.namecheap.com/support/knowledgebase/article.aspx/10816/2178/how-to-use-app-passwords-for-private-email/).

If your interface differs, stop and establish which version applies.

## Inventory

| Mailbox | App and device | App-password label | mSecure record title | Receive verified | Send verified |
| --- | --- | --- | --- | --- | --- |
| | | | | | |

## A. Establish current behavior

1. Select one app/device. Record its password-entry label, if known.
2. Restart or reconnect it so a previously open connection is not the only evidence.
3. Send a harmless uniquely titled message to an agreed external mailbox.
4. Reply from that external mailbox and confirm receipt in this app.
5. If both work and no password replacement is intended, record GREEN for this
   app's connectivity. Do not claim unused or old credentials are revoked.

## B. Replace an app credential when intended

1. Choose a label identifying the device and application.
2. Use the documented route above to create a replacement.
3. Store the generated secret in the corresponding mSecure app record.
4. Update this client's incoming and outgoing authentication settings as needed.
   Preserve its server, port and encryption settings unless separately diagnosed.
5. Reconnect and repeat the send/receive round trip. A saved settings dialog alone
   is not proof.
6. Establish whether the old credential is shared by other clients. Migrate those
   clients before retiring it, or record the explicitly intended interruption.
7. Remove only the identified retired app-password entry.
8. Where the client permits a controlled reconnect test, try the retired credential
   once. It should fail authentication. Restore the replacement and verify access.
   Do not confuse an open connection with a new authentication attempt.
9. If the retired credential cannot be tested, record that limitation; do not call
   its rejection observed.

## Acceptance

GREEN for connectivity: every listed in-scope app passes new send/receive checks.

GREEN for replacement: replacement works and the identified retired credential
has been removed; record separately whether rejection was actually tested.

RED: a required app fails or a retired credential still authenticates.
BLOCKED: credential ownership, shared usage or provider controls cannot be established.

