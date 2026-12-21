# UAD 3.6 MVP 1.0 — remaining implementation and verification

Updated 2026-12-14. Start with **FIX-01** for the production safeguard and
**IT-89R1S1** for the first customer graph test. The two can proceed independently.

[ADR-0026](../docs/decisions/adr-0026-test-first-construction-of-the-customer-knowledge-graph.md)
is proposed. This plan applies its test-first approach to customer graph work.
SQLite remains the operational customer store. GraphDB availability under IT-76
does not establish that GraphDB can replace it. **IT-88 remains deferred beyond MVP 1.0.**

IT and IS references identify governing requirements. IT-89 IDs below are
proposed for the next feature file. FIX, WORK and VERIFY IDs are local checklist
references. Reuse an existing scenario's evidence wherever it proves the same claim.

## Confirmed defect

- [ ] **FIX-01 · IS-7R2S2 — Refuse development credits in production.**
  The [provisioning utility](../utilities/customer-validation/add_development_test_credit.py)
  checks acknowledgment and validator membership but lacks an explicit production
  refusal. First test with synthetic data and a production configuration. Require
  refusal before any write, unchanged balances and no credentials in diagnostics.
  Retain a positive test for the dedicated development store.

## Remaining implementation

| ID | Governing features | Work required for release |
| --- | --- | --- |
| ~~WORK-01~~ | ~~IT-79~~, ~~IS-5~~ | Connect actual invitation delivery and persist the verified identity, account and membership through signup and activation. Demonstrate recovery after restart or retry without duplicate accounts or grants. Reuse the existing invitation handler and IS-5 protections. |
| ~~WORK-02~~ | ~~IT-85~~, ~~IT-86~~ | Complete registration, registry verification and outage recovery. Enforce license uniqueness, roster history, client-specific visibility and charging the ordering account. Start roster graph work with IT-89R1S1–S3 below. |
| ~~WORK-03~~ | ~~IT-80~~, ~~IT-85R2~~, ~~IS-5~~ | Apply the approved offer and one-grant-per-verified-license rules across entry paths. Complete expiration, consumption order and low-balance warnings. Reuse prior-grant and concurrency protections. |
| ~~WORK-04~~ | ~~IT-81~~, ~~IS-6~~ | Securely retain eligible submissions when credit is insufficient. Enforce ownership, expiry, deletion and content integrity. Require explicit resumption and prove a retry cannot charge or execute twice. |
| ~~WORK-05~~ | ~~IT-82~~, ~~IS-2 through IS-4~~| Configure a real provider at the [checkout boundary](../app/api/customer_validation_entry.py). Preserve server-controlled purchase terms, verified payment evidence, destination checks and duplicate protection. Verify merchant payout separately from credit issuance. |
| ~~WORK-06~~ | ~~IT-83~, ~~IS-7~~ | Implement authorized refunds, disputes, credit holds, recovery and attributable adjustments. Preserve original events and customer-visible history. |
| WORK-07 | IT-84, ~~IS-7~~ | Record the approved financial authority and outage policy. Test purchase, grant, consumption, adjustment and payout relationships before adding RDF. Implement recoverable synchronization and reconciliation. Replaying provenance must never repeat a financial effect. |

Resolve open policy choices before implementing the affected scenario. These
include registry matching, offer terms, retention and deletion, provider and
refund rules, and financial authority. The IT-87 allowance is settled.

## Proposed IT-89 — construct the customer knowledge graph test first

Use these IDs to trace graph evidence back to the work above. They do not add
a separate migration requirement to MVP 1.0. Apply the relevant checks when
a release feature depends on that graph behavior.

| Proposed scenario | First executable expectation | Trace |
| --- | --- | --- |
| IT-89R1S1 | An authorized query for an appraiser on A and B returns exactly A and B. C lists another appraiser. An empty result and an extra C both fail. | WORK-02, IT-85R3 |
| IT-89R1S2 | The appraiser retains authority on the personal account. Neither roster entry confers administration of A or B. Check through the application as distinct callers. | WORK-02, ADR-0025 |
| IT-89R1S3 | End the A roster entry. Only B remains active. Preserve A's history, B's entry and the personal account. | WORK-02, IT-85R3 |
| IT-89R2S1 | After committing onboarding, close the session and start a fresh process. Retrieve the same identity, account and membership without recreating them. | WORK-01, IT-79 |
| IT-89R2S2 | Accept a valid membership and reject one missing its required account. Check the SHACL focus node and violation, then separately verify rejected persistence leaves committed state unchanged. | WORK-01, WORK-02 |
| IT-89R3S1 | Replay a financial event and interrupt synchronization. Recover one attributable representation, reconcile the balance and expose any disagreement without issuing credits again. | WORK-07, IT-84R2–R3 |
| IT-89R3S2 | Race eligible requests for one grant or the last included validation. Read back one effect, the correct balance or allowance and matching provenance from the candidate store. | WORK-03, IS-5R3, IT-87R1S5 |

### Evidence required for each graph change

1. Record the scenario ID, competency question or invariant, baseline revision
   and relevant existing test results. For untested existing Turtle, characterize
   current behavior separately before testing the change.
2. Prepare isolated synthetic facts and a counterexample. Derive the expected
   answer independently. For inference, omit the conclusion and repeat with
   a necessary premise removed.
3. Run the test before extending the graph. Record the specific RED mismatch.
   A setup or collection failure is blocked evidence. If already GREEN, vary
   an input to prove sensitivity and link the existing capability.
4. Add the minimum required vocabulary, mappings, shapes, queries or operations.
   Run GraphDB-dependent checks against an isolated repository with the intended
   configuration. Refactor and rerun the affected semantic and application tests.
5. Retain the scenario ID, test node, observed result, changed artifacts,
   revision and regression evidence together. Preserve earlier iteration history.

**Separate decision before any store switch.** Demonstrate transaction integrity,
account isolation, data reconciliation, recovery and rollback before moving
operational records. Keep the existing store authoritative until that decision.
A general OTDD framework and a retrospective audit of all Turtle files are outside this release.

## Verification still required

These items need evidence. Their presence here does not establish a defect.

| ID | Scope | Evidence needed to close |
| --- | --- | --- |
| VERIFY-01 | IT-66, IT-75, development store | Confirm the restored profile, active validator membership and credits use the server's store. Rerun the three blocked cases. Investigate the prior missing database separately from any lock errors. |
| VERIFY-02 | IS-1, IT-66, IT-75, Phase 2 | Confirm the prepared account opens after WorkOS sign-in, authenticated tests reuse the session in isolated contexts, sign-out runs last and temporary state is discarded. Retain a complete passing Phase 2 log. |
| VERIFY-03 | IT-71, IT-72 | Match worker and load measurements, durable history, alerts and reproducible usage summaries to scenario evidence. Identify any uncovered behavior after checking external monitoring. |
| VERIFY-04 | IT-63 | Exercise the supported API through a real network server and retain staging results. |
| VERIFY-05 | Deployment, IT-76, IS-8, IT-82 | Verify persistent storage, backup restoration, GraphDB startup and recovery, HTTPS and callbacks, encryption, crash-dump restrictions, session continuity and provider payment and payout evidence in the target environment. Account for platform-specific skips. |
| VERIFY-06 | Final release regression | Run both phases on the same candidate revision. Record the revision, phase totals, exit codes, skips and exclusions. Keep both logs and `regression-partition.ttl`. Trace superseded allowance expectations to IT-87. |

## Completed evidence to reuse

- ~~IT-87 — initial validation plus ten resubmissions~~. 17 passed. A passing
  result preserves remaining allowance.
- ~~IS-8 — startup credential lifecycle~~. 37 passed, 2 skipped. Deployment
  checks remain under VERIFY-05.
- ~~IT-73 invitation page and IS-5 activation protections~~. The
  [onboarding route](../app/api/customer_validation_entry.py) handles GET and
  HEAD. IT-73 and IS-5 passed together. Delivery and durable signup remain WORK-01.
- ~~IT-76 — GraphDB startup gate~~. 35 passed.
- The seven updated WorkOS and Validation API test files passed 83 cases in
  isolation. Confirm the saved project copies in VERIFY-06.
