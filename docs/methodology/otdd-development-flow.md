# Ontology Test-Driven Development (OTDD) Development Flow

> **Status:** Working Notes
>
> This document captures the emerging Ontology Test-Driven Development
> (OTDD) methodology as practiced during development of the UAD 3.6
> Validation project.
>
> It is intentionally iterative and will evolve as additional experience
> is gained. After completion of the UAD project this document will move
> into the dedicated OTDD project.

---

# Overview

Traditional Test-Driven Development (TDD) begins after software
requirements have been established.

Ontology Test-Driven Development (OTDD) begins earlier.

OTDD first validates the meaning of the system being built before
software testing begins.

In short,

> **The "O" precedes the "TDD".**

---

# Development Flow

```
============================
Ontology Test-Driven Development
============================
        │
        ▼
Business Meaning
(.md,.rdf,.pdf,.xlsx)
        │
        ▼
Meaning Validation
(SHACL, SKOS, Competency Questions)
        │
        ▼
    Ontology
    (.ttl)
        │
        ▼
Ontology Validation
(SHACL, Reasoning, Competency Questions)
        │
        ▼
Architecture
        │
        ▼
Architecture Validation
(Review, Characterizati Tests,
 Architectural Tests)
        │
        ▼
Architecture Decision Record
        │
        ▼
============================
Behavior-Driven Development
============================
        │
        ▼
BDD Feature
        │
        ▼
=========================
Test-Driven Development
=========================
        │
        ▼
Pytest Tests
        │
        ▼
Implementation
        │
        ▼
Executable Product
(executable, application,
 web service, product library,
 knowledge graph)
        │
        ▼
Human Evaluation
(User, Domain Expert,Developer)
        │
        └──────────────────────┐
                               │
                               ▼
                     Business Meaning
```

---

# Meaning Validation

Meaning validation confirms that the business concepts have been
correctly understood before implementation begins.

Typical activities include:

- identifying domain concepts
- defining terminology
- eliminating ambiguity
- distinguishing business concepts from implementation concepts
- validating business understanding with domain experts

Typical discoveries are semantic, not software defects.

Examples from the UAD project include:

- Configuration changes the user experience.
- Configuration does not change the validation pipeline.
- RDF Projection is a pipeline stage.
- Turtle is a developer artifact, not a user artifact.

---

# Ontology Validation

Ontology validation confirms that the conceptual model faithfully
represents the validated business meaning.

Validation techniques include:

- competency questions
- ontology review
- SHACL validation
- consistency checking
- traceability to governing specifications

---

# Architecture Validation

Architecture validation confirms that the software architecture
implements the ontology.

Examples include:

- pipeline ordering
- separation of concerns
- artifact lifecycle
- configuration model
- user experience model

---

# TDD

Once the ontology and architecture have been validated, traditional
Test-Driven Development begins.

Typical cycle:

1. Write failing test.
2. Implement smallest change.
3. Green.
4. Refactor.

OTDD does not replace TDD.

OTDD establishes the semantic foundation upon which TDD operates.

---

# Human Evaluation

Executable software remains subject to human evaluation.

During UAD development each visible iteration is reviewed by executing

```
python -m uvicorn app.main:app --reload
```

and evaluating the resulting application from the user's perspective.

Questions include:

- Is the workflow understandable?
- Is the terminology correct?
- Does the application express the intended business meaning?
- Does this iteration improve the product?

---

# Two-phase regression

Every future feature or fix that affects **authentication, authorization or financial processing** must pass both regression phases before commit. This includes changes to sessions, roles, account boundaries, credits, payments, refunds, settlement or financial recovery. Apply the rule even when only one area changes.

## Feature authoring

Identify affected areas during planning. Include the following acceptance criteria in the feature or reference this section and name the existing customer journey that must still work. Use IT-97R16 as the example. Include both an allowed operation and a denied or failed operation. Register any new interactive test file in `INTERACTIVE_FILES` in `regression_phase_runner.py` before starting the run. Check collection and exclusions for required cases.

## Pre-commit acceptance criteria

1. **Focused tests.** Run the affected automated acceptance tests together. Check every required example against its scenario ID. A missing, skipped or failing required case blocks acceptance. Record manual checks separately. Never launch the regression scripts from a test in the suite they run.
2. **Phase 1.** Keep UAD running and GraphDB ready. From the repository root, run `run-regression-phase-1.bat` with the development setup it requests. Use test services and credentials only. Run no concurrent tests. Require completion of every selected test and exit code 0.
3. **Phase 2.** Replenish two development credits, then run `../../run-regression-phase-3.bat` in the same terminal with the unchanged candidate and partition. Stay available for hosted sign-in. Require all selected tests to finish, Phase 2 exit code 0 and combined exit code 0.
4. **Existing workflows.** Verify the affected customer journey and its access or financial safeguards from the results. Record the test IDs and any required manual evidence. Sandbox evidence does not establish live payment readiness. Keep live verification in a separate authorized LQAS.
5. **Evidence.** Retain `regression-phase-1.log`, `regression-phase-2.log` and `regression-partition.ttl` together with the candidate revision, run ID and review outcome. Both logs must match the partition run ID. Compare the selected, started and finished test IDs per phase, including counts. The selections must be disjoint and cover the eligible set. Every eligible ID must start and finish once in its assigned phase. Require `Combined execution covers every eligible test exactly once: True`. Review exclusions and skips separately. The earlier focused run is outside this count.

**Recovery.** Missing or inconsistent evidence, a failed or incomplete run, or a change to the candidate invalidates acceptance. Preserve the artifacts before a restart because the scripts overwrite them. Correct the issue and start a fresh Phase 1. Never edit or reuse a consumed partition to repeat Phase 2.

---

# Core Principle

Ontology precedes implementation.

Business meaning precedes ontology.

Validation occurs at every level.

OTDD therefore complements TDD rather than replacing it.

```
Meaning
    ↓
Ontology
    ↓
Architecture
    ↓
TDD
    ↓
Implementation
```

---

# Current Status

This document represents the current understanding of OTDD as developed
during implementation of the UAD 3.6 Validation project.

It is expected to evolve through continued application and experience.