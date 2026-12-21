# UAD financial transaction audit

Working tree review before IT-84F3R1S1. SQLite is authoritative under ADR-0027. A local commit, a provider action and an RDF publication are separate outcomes. A committed row can serve as durable publication work if it has stable identity, complete replay evidence and a reliable discovery path. This review does not prescribe a separate outbox table.

## Evidence and limits

Reviewed application financial writers, provider routing, projection, recovery, and the site onboarding copy. Development credit provisioning is synthetic and outside commercial publication. Historical proposals, test doubles and fixtures are not running services. No live provider or GraphDB operations were attempted. Code inspection establishes transaction boundaries, not crash safety at every instruction.

The preceding local run passed 116 tests across IT-67R4S2, IT-79R3S2, IT-80 and IT-82 through IT-84 including F1/F2. A separate temporary extension of IT-79R3S2 reproduced three invitation recovery failures after onboarding retry. The grant stayed committed but projection raised "No matching committed complimentary grant". These diagnostics are separate from the regression suite. New scenarios are specifications pending executable tests.

## Write and recovery inventory

Paths below are relative to app unless stated otherwise. Line references apply to the audited working tree.

| Operation | SQLite boundary and downstream evidence | Disposition |
|---|---|---|
| Store lifecycle | adapters/customer_validation_store.py:95–101 commits on normal exit and rolls back escaping exceptions. A normal early return can commit. | IT-92 tests actual failure boundaries and replay. |
| Quote, acceptance, checkout | api/customer_validation_entry.py:1374–1711 stores terms and reserves purchase/key before external creation. Response is saved separately. A replay without session ID stops at pending. Reconciliation requires that missing ID at 2230. Capture matches by checkout ID at 1896. | IT-95R1. Preserve the original provider key in adapters/stripe_checkout.py:91–116. |
| Capture, notification retry, mismatch and reconciliation | api/customer_validation_entry.py:1889–2085 uses one write transaction for issuance, lot, history, settlement details and purchase. Unknown checkout goes to discrepancy handling. | No split local issuance found. IT-92 adds failure coverage. |
| Grants | services/customer_invitations.py:949–986 and 1138–1225 commit grant and lot with eligibility or activation. site/customer_invitations.py also writes older grant shapes. services/validation_credits.py:712–739 requires signup and license evidence. | IT-93. Invitation failure reproduced. Historical signup incompatibility identified by inspection. |
| Expiration and selection | services/account_cycle_validation.py:218–297 filters availability. services/validation_credits.py:1004–1012 checks expiry while reconciling. Time passing is not itself a SQLite write. | IT-90 governs deadlines. Preserve original terms. No separate commercial adjustment writer found for the adjustment projection. |
| Debit, pending resume, covered resubmission, result and reversal | services/account_cycle_validation.py:728–949 commits acceptance before execution. Result and caught failure compensation use later transactions at 997 and 1058. No abandoned-attempt recovery writer found. | IT-96 covers process death, separate from ordinary exceptions. IT-92 tests each transition. |
| Refund request, completion, release and overlap | services/validation_credits.py:174–390 commits hold before dispatch and settles verified outcomes separately. Provider response correlation is another transaction. No application caller found for request_credit_refund. API reconciliation at 2292 uses the override only. | IT-95R2. Configured adapter lacks request_refund and verify_refund. Unknown outcomes must stay held. |
| Dispute opening, resolution and refund transfers | services/validation_credits.py:434–623 groups lot, dispute, history and overlap writes. adapters/stripe_checkout.py:135 accepts checkout and payout events but lacks refund and dispute routing expected by api/customer_validation_entry.py:1808–1831. | IT-95R2 plus IT-94R1S3. |
| Payout arrangement, reconciliation, failure and verification | main.py:287–315 and services/merchant_payouts.py:72–123,210–290 persist local evidence separately. Paid payout projection at 125–183 reads a merchant key, not a credit event. | IT-94R1S1–S2. Credit replay alone cannot discover payouts or supersede a paid projection after failure. Verification reports and arrangements are operational records, not credit events. |
| Publication, recovery and corrections | services/validation_credits.py:874–962 reads committed events and adds RDF statements individually. Unsupported kinds are filtered. Projection errors can stop an account pass. Correction at 1058 is a separate RDF audit operation. | IT-94 covers exceptions and incomplete writes. IT-84F3/F4 retain relationship and correction scope. IT-91 covers automatic scheduling, which is not wired into these helpers. |
| Development-only credit | utilities/customer-validation/add_development_test_credit.py:54–72 groups synthetic lot and history. | Exclude from commercial evidence and financial readiness claims. |

## Priority and decisions

1. Close configured provider and interrupted charge/validation gaps before relying on unattended money movement (IT-95, IT-96). Automatic compensation in IT-96 is proposed only for proven abandonment without a result.
2. Cover invitation recovery and merchant/exception discovery before declaring full reconciliation (IT-93, IT-94).
3. Apply IT-92 to existing and future transitions. It is a verification gap, not evidence that every listed transaction currently fails. Include rolled-back writes and lost acknowledgements in integration testing.
4. Keep IT-91 scheduling, IT-90 expiration, and IT-84F3/F4 in their existing files. No database replacement is required by these findings.

## Transaction boundary proposed in IT-94R2

Commit the financial effect and replay evidence in one SQLite transaction. Release its write lock before network I/O. Publish all related RDF statements for one logical event in one GraphDB transaction. Verify before acknowledging success in a separate SQLite transaction. A lost acknowledgement requires read-back by stable identity. IT-94R1S5 covers incomplete evidence already present from older writers. New transactional publication must never expose partial writes. This provides eventual agreement, not a distributed atomic commit.
