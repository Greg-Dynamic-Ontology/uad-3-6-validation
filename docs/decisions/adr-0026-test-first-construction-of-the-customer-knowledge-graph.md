# ADR-0026: Test-First Construction of the Customer Knowledge Graph

- Status: Proposed
- Date: 2026-12-14
- Refines: ADR-0006 (Ontology Test-Driven Development)
- Related decisions: ADR-0019 (Regression Recovery Without Rewriting IT History),
  ADR-0021 (Prioritize UAD Delivery and Defer General OTDD Mechanics),
  ADR-0025 (Appraiser-Level Accounts and Client Rosters)
- First proposed application: IT-89
- Scope: Construction and evolution of the UAD customer knowledge graph

## Context

ADR-0006 adopted Ontology Test-Driven Development (OTDD) for UAD. Some
Turtle artifacts were written before executable tests established what
knowledge they needed to represent. A passing test written afterward can
show what the graph does today. It leaves open which requirement drove
the original modeling decision.

The customer knowledge graph gives us an opportunity to make that sequence
visible. UAD already has customer workflows, SQLite records, an RDF
persistence adapter and a GraphDB startup check. Those assets give us
examples and prior evidence. We still need to demonstrate which questions
the graph can answer, which changes it can safely accept and what it
preserves across sessions.

## Decision

**Write and run an executable test of the required behavior before
constructing or extending the governed customer knowledge graph.**

Every new class, property, relationship, inference rule, constraint or
graph operation must serve an identified requirement. One scenario may
justify several related modeling choices. We do not require a separate
test for every triple.

### 1. Start with a question or a business invariant

Express the requirement in a numbered Gherkin scenario using customer
and business language. Identify the facts available to UAD, the action
or question, the expected outcome and any outcome that must be prevented.

For a query, specify the expected answers and relevant exclusions. For a
change, specify the permitted result and what must remain unchanged. For
an inference, distinguish the supplied facts from the conclusion UAD is
expected to derive.

### 2. Establish the evidence before changing the model

1. **Baseline.** Run the relevant existing tests and record any prior failures.
2. **Arrange.** Prepare the smallest representative examples, including a
   counterexample that would expose an incorrect answer. Use synthetic
   customer data in an isolated test graph. Start empty for a new graph
   or load the last accepted version when extending one.
3. **RED.** Run the new test against the baseline. Record the missing or
   incorrect behavior. An unavailable server, invalid fixture or test
   collection error blocks the test and supplies no evidence of a missing
   semantic capability.
4. **GREEN.** Introduce only the vocabulary, mappings, shapes, queries,
   updates or application behavior needed to satisfy the requirement.
   Preserve the assertions that established RED.
5. **Refactor and regress.** Improve the model, rerun the affected semantic
   and application tests, and verify that prior requirements still hold.
6. **Record.** Link the scenario, test, observed result, implementation
   artifacts and regression evidence in the iteration history.

If the first run is already GREEN, verify that the test can detect a
wrong answer by changing a relevant input in an isolated example. Record
the existing capability and reuse its evidence. Do not manufacture a
failure by removing working behavior from the project.

### 3. Test each claim where it can be demonstrated

| Claim | Required evidence |
| --- | --- |
| The graph answers a competency question | Execute the query and compare its complete answer set with independently specified expectations. |
| A relationship is inferred | Supply only the premises. Check the conclusion and a counterexample with a necessary premise absent. |
| A SHACL constraint detects invalid data | Run conforming and violating examples. Identify the expected focus node and violation. |
| An invalid write is rejected | Attempt the write through the supported persistence path and read back the committed state. |
| A caller can access only authorized accounts | Exercise the application as distinct callers and check both permitted results and excluded information. |
| Knowledge survives a restart | Commit the change, close the original session and retrieve it through a fresh application process. |
| A debit or grant occurs only once | Exercise retries and competing requests against the intended store. Verify the committed balance, entitlement and provenance together. |

Test fixtures may describe input facts in Turtle before implementation.
They must not supply the very conclusion the test is meant to establish.
Expected answers must be independent of the query or generator under test.
Where a claim depends on GraphDB behavior, run it against an isolated
GraphDB repository with the intended configuration.

### 4. Worked example for IT-89

**Competency question.** Which client rosters include this appraiser,
and what authority follows from being listed?

Given an appraiser who owns a personal account, place that appraiser on
the rosters of lender A and appraisal management company B. Include a
third organization C whose roster lists a different appraiser.

- The authorized roster query for the first appraiser must return exactly
  A and B. Returning every organization or returning nothing must fail.
- The appraiser retains the established authority on the personal account.
  Neither roster entry grants administrative authority over A or B.
- Remove the appraiser from A's roster and repeat the query. Only B
  remains. The personal account and B's roster entry remain unchanged.

Write these expectations before choosing how to represent roster
participation in RDF. The example illustrates the method. ADR-0025 and
the governing feature scenarios determine the approved business rules.

## Existing artifacts and iteration history

Preserve earlier decisions, features and recorded test outcomes. When a
change touches an existing Turtle artifact without prior test evidence,
first capture its relevant current behavior in a characterization test.
Then test the requested change separately. Record what was observed and
when. Avoid retroactively claiming a RED run.

Apply this practice incrementally as UAD work reaches each artifact.
Consistent with ADR-0021, existing Gherkin, pytest and repository tooling
are sufficient. A general OTDD framework and a review of every historical
Turtle file are outside the scope of this decision.

## Consequences

The project can trace a modeling choice from a customer need through a
failing example to a working graph. Maintaining independent fixtures and
running persistence and concurrency tests adds work to each affected
iteration. That work also gives us evidence for deciding whether GraphDB
can safely own customer records.

This decision leaves the current system of record in place. A separate
migration decision must address transaction integrity, account isolation,
data reconciliation, recovery and rollback before switching operational
customer workflows to GraphDB. IT-76 startup availability alone establishes
none of those properties.
