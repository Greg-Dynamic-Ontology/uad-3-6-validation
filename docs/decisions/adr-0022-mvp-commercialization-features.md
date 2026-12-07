# ADR-0022: UAD 3.6 MVP Commercialization Features

- Status: Proposed
- Date: 2026-12-07
- Scope: Customer registration, beta participation, credit balances, and insufficient-credit recovery

## Context

UAD 3.6 needs a coherent customer journey from prospective customer to
invited beta tester to paying customer.

Four proposed Gherkin feature files describe this commercialization
package. They have not yet been reconciled against the existing feature
inventory, implementation, or passing tests. Some requirements may already
be implemented.

This ADR records the proposed scope and identifies policies that require
explicit decisions before their dependent scenarios can be finalized.

## Decision

Propose the following four feature areas for the UAD 3.6 MVP
Commercialization Package:

| Suggested series | Feature file | Rules | Scenarios |
| --- | --- | ---: | ---: |
| IS | `govern-customer-registration.feature` | 5 | 8 |
| IT | `govern-beta-tester-participation.feature` | 4 | 9 |
| IT | `govern-customer-credit-balances.feature` | 5 | 8 |
| IT | `govern-insufficient-credit-recovery.feature` | 6 | 10 |
| **Total** | **4 feature files** | **20** | **35** |

These counts describe the proposed package before reconciliation. They
do not establish that 35 new scenarios must be implemented.

### Customer registration

Support self-service registration through WorkOS.

Registration and account access must be reconciled with existing identity,
account-linking, and authorization requirements rather than introducing
a second registration or authorization model.

### Beta-tester participation

Support personalized email invitations for selected beta testers.

Propose a $50 complimentary credit grant tied to the intended recipient's
verified identity. Prevent duplicate grants when an invitation or grant
request is retried.

The meaning of the $50 grant must be reconciled with the existing credit
catalog and validation-credit units before implementation. This ADR does
not define a conversion into a particular number of validations.

### Customer credit balances

Provide transaction provenance for credit purchases, complimentary grants,
and consumption.

Prevent duplicate grants and duplicate validation charges. Reuse existing
payment-verification, credit-ledger, and idempotency requirements wherever
they already satisfy these behaviors.

### Insufficient-credit recovery

Preserve a pending validation submission when insufficient credits prevent
it from proceeding, subject to an approved secure retention and deletion
policy.

Allow the customer to purchase additional credits and resume validation
without creating duplicate charges or losing the pending submission.

Explicit customer resumption is proposed. Automatic resumption is not
established by this ADR.

## Outstanding Policy Decisions

| Decision | Status |
| --- | --- |
| Beta invitation expiration | Open |
| Complimentary credit expiration | Open |
| Minimum credit purchase | Open |
| Low-credit warning threshold | Open |
| Promotional versus purchased credit consumption order | Open |
| Pending XML retention and deletion policy | Open |
| Refund policy | Open |
| Validation resumption | Explicit resumption proposed; approval pending |
| Interpretation of the $50 grant in existing credit units | Requires reconciliation |

Unresolved policies must remain identified in the feature files. Neither
implementation nor test expectations may silently establish these policies.

Where an existing approved requirement already resolves a policy, reference
that requirement and resolve any conflict before adding a new rule.

## Reconciliation with Existing Features

Before assigning identifiers or beginning implementation:

1. Compare each proposed rule and scenario with the existing feature
   inventory.
2. Identify matching requirements, implementations, and tests.
3. Reuse existing requirements and passing tests where they cover the
   proposed behavior.
4. Identify genuine gaps and conflicts separately.
5. Resolve conflicts explicitly without overwriting implemented feature
   files.
6. Revise the proposed package and its counts to reflect the reconciled
   scope.

The proposed filenames and suggested series do not authorize replacing or
renumbering existing features.

## OTDD Approach

Feature, rule, and scenario identifiers remain unassigned until
reconciliation is complete.

For each retained scenario:

- Assign identifiers according to the project's established convention.
- Trace the scenario to its governing requirement and policy decisions.
- Reuse existing acceptance tests where appropriate.
- Add tests for uncovered behavior.
- Record the observed result honestly; an already implemented scenario may
  begin GREEN.
- Do not manufacture RED or weaken assertions to justify new implementation.
- Run affected tests and the full regression phases before release approval.

## Consequences

### Benefits

- Defines a coherent path from registration through beta participation to
  paid validation.
- Makes credit grants, purchases, and consumption traceable.
- Protects customers from duplicate grants and validation charges.
- Provides a recovery path when a customer lacks sufficient credits.
- Avoids duplicating requirements and implementation already present.

### Responsibilities and Constraints

- Business-policy decisions remain necessary before dependent behaviors
  can be finalized.
- Retaining pending XML introduces security, retention, and deletion
  responsibilities.
- The complimentary grant must be consistent with the existing credit model.
- Feature reconciliation may reduce or change the proposed scope.
- Acceptance of this ADR would establish direction; it would not certify
  implementation completeness or production readiness.

## Implementation and Verification Status

The package is proposed and has not yet been reconciled against the existing
feature inventory.

This ADR does not claim that the four proposed feature files are installed
in the repository, that their scenarios are newly implemented, or that they
have passed testing.

Preparing this document does not modify application behavior, send beta
invitations, provision credits, or run tests.