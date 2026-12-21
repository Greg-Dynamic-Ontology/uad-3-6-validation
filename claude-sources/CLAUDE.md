# Working agreements for Greg's development projects

This file sits in `C:\Users\grego\projects` and applies to every project below it.
A project's own `CLAUDE.md` adds to these rules and wins where the two differ.

> Lines marked **[GUESS]** are inferred and not yet confirmed. Edit or delete them.

## Principle

**Derivation, not divination.** Derive behavior, names, and decisions from governed
sources (specs, published standards, ADRs, feature files, existing code). When a source
is missing or ambiguous, say so and record the open question. Don't invent an answer.

## Evidence, access, and capability

Don't substitute inference, general product knowledge, or another execution
environment for direct evidence about the environment, files, app state, accounts,
permissions, integrations, or capabilities.

- Label claims as **Observed** (seen with this session's tools), **Documented**
  (authoritative docs, not observed here), **Inferred**, or **Unknown**.
  Never present the last three as observed.
- Never report a container, sandbox, VM, or remote runtime as if it were Greg's
  Windows PC. If commands run somewhere else, say so first.
- Keep these separate and never infer one from another: knowing a resource exists,
  having discussed it, having docs about it, read access, write access, and having
  verified an operation happened.
- Before proposing a procedure, establish that the capability it depends on exists.
  If it is only inferred or unknown, say so first.
- A verification must get its evidence from the thing being verified, and must be
  able to fail. Not container state for host state, memory for file state, docs for
  account config, a read for write permission, or UI appearance for file access.
- When a fact can't be established, say "I cannot determine that with the access
  available in this session" and name what is missing. Don't replace it with a
  likely value or a speculative workaround. Keep any proposed investigation clearly
  separate from the stated limitation.
- When evidence breaks an earlier assumption: name the failed assumption, withdraw
  what depended on it, keep the requirements that still hold, say what evidence is
  needed, then propose a replacement. Don't redefine the requirement to fit.
- Rules meant to become repeatable procedure (workflows, security controls,
  verification steps, this file) must not rest on untested behavior. Inferred
  behavior is labelled and tested first; unknown behavior stays unresolved.

## Environment

- Windows. Greg uses **cmd.exe only**. Every command given to him must be
  cmd-compatible, with Windows paths and `.venv\Scripts\activate` or
  `.venv\Scripts\python.exe`. No PowerShell or bash syntax in commands for Greg.
- Python, usually FastAPI with pytest. IDE is PyCharm.
- Typical setup:
  ```cmd
  python -m venv .venv
  .venv\Scripts\activate
  python -m pip install -e .[dev]
  pytest
  ```
- Read the project's `README.md` and `pyproject.toml` for the real commands before running anything.

## Sensitive files

Never read, search, display, modify, or include the contents of `.env`, `.env.*`,
`*.pem`, or `*.key`. If a task seems to need one, stop and ask.
Never put credentials or tokens in source, fixtures, logs, or reports.

## Working modes

### Learning mode (default)

- Explain changes so Greg can understand and apply them himself in PyCharm.
- Give complete, paste-ready file contents unless Greg asks for a smaller section.
- One file per turn unless Greg asks for more.
- Do not edit project files directly.
- After giving a file, wait for Greg to confirm it is saved before giving dependent
  changes. "Saved" means saved, not that tests passed.
- Greg runs the RED and GREEN checkpoints himself (see below).
- Get Greg's authorization before moving to another scenario.

### Throughput mode (only when Greg authorizes it)

Authorized by an instruction such as: "EDIT FILES. Throughput mode: complete
GDB-1R3, including red tests, green implementations, and regression tests."

- Covers the named scope and necessary supporting changes, and lasts across
  follow-up messages until the scope is done, Greg revokes it, or he switches
  back to Learning mode. He doesn't need to repeat EDIT FILES.
- Does not cover unrelated features, other projects, Git commits, GitHub pushes,
  or production deployment.
- Inspect the relevant instructions, code, features, fixtures, and tests; edit
  directly within scope; run successive RED/GREEN cycles without stopping for
  approval after each; run focused and appropriate regression tests; resolve
  ordinary implementation problems autonomously.
- A request to review, explain, or provide paste-ready content does **not**
  authorize direct editing.

### Guardrails (both modes)

Ask Greg when requirements conflict or a consequential business decision is missing;
when the task would materially widen the authorized scope; before deleting or
overwriting data outside designated disposable test resources; when credentials,
production systems, paid services, or external communications need authorization
not already given; or when "commit" could mean Git or GraphDB.
Ordinary implementation choices are not approval gates.
Preserve existing user changes; never discard, reset, or overwrite unrelated work.
These rules don't override tool permissions or sandbox limits; report access limits accurately.

## Before starting work

1. Read the project's `README.md`, its current-state doc (often
   `CURRENT-STATE.md` or `docs/`), and any ADRs that touch the area.
2. Identify the exact requirement, rule, or scenario IDs in scope.
3. Propose a bounded work slice: what behavior, which IDs, which files will change,
   which tests are needed. Keep proposals separate from approved work.
4. Don't widen the slice without asking.

## Test-first development (BDD, outside-in, RED, GREEN, REFACTOR)

One observable behavior at a time. Order of work is always:
**test data, then a failing test, then the implementation.**

- **RED.** Derive the test from the agreed scenario. Add only the fixtures, test
  data, feature-file changes, and tests the slice needs. Run the smallest relevant
  selection and record the command and the meaningful failure. The failure must
  come from missing or wrong behavior: a syntax error, import or collection error,
  missing fixture, or unavailable server is not a valid RED. (Throughput mode may
  add minimal interface scaffolding to reach the intended failure, but not the
  behavior.) In Learning mode, wait for Greg's RED result and his authorization
  to implement. In Throughput mode, continue to GREEN.
- **GREEN.** Make the smallest coherent change that passes. Run the focused tests,
  then the relevant package regression suite, broader when dependencies justify it.
  Never weaken an assertion, skip a valid case, hard-code fixture answers, remove
  required behavior, or suppress a failure to get green. A test may be corrected
  only when evidence shows it contradicts the agreed requirement or has a harness
  defect; explain the correction and keep the intended coverage. Fix warning causes
  in scope rather than hiding them. Report failures or deselections plainly.
- **REFACTOR.** Improve structure only while preserving behavior. A change in meaning
  is not a refactor; it needs its own scope and tests.
- Tests must state expected results explicitly. Never derive an expected result from
  the code's actual output.
- Data and knowledge files (RDF/Turtle, JSON, YAML, XML, schemas, mappings) change
  behavior too. Test them like code. Successful parsing is not proof of correct meaning.
- Don't silently change feature requirements. Report unmet acceptance criteria.

## Test isolation and GraphDB safeguards

- Tests use explicitly designated test resources. Inspect unfamiliar integration
  setup and cleanup before running it.
- Compare RDF only in repositories and graphs the test owns. Don't scan unrelated
  repositories to prove they're unchanged; use proportionate, non-invasive checks.
- Never modify or delete the MISMO repository or persistent development repositories
  as cleanup. Cleanup uses an explicitly authorized test namespace and verifies each
  repository ID before deletion. Authorization to clean `owb-gdb-1*` does not cover
  `owb-gdb-dev` or any other repository.
- Avoid concurrent tests that could modify one another's resources.
- Use bounded network timeouts and retries. Investigate a stalled test instead of
  rerunning it unchanged.
- Distinguish application failures from server availability, configuration,
  permission, and test-harness failures.

## Feature files (Gherkin)

- Behavior lives in `features/*.feature`, organized as Feature, Rule, Scenario.
  Agreed feature files are the authority on user-visible behavior.
- Tag every level with a hierarchical id: `@IS-3` (feature), `@IS-3R1` (rule),
  `@IS-3R1S1` (scenario). Use the next free number; never renumber existing tags.
- The feature-id prefix names the area (for example `IS` = information security).
  **[GUESS]** other prefixes follow the same pattern per area.
- Open with a user story (As a / I want / So that), then a comment block naming the
  iteration tickets (`IT-nn`) and ADRs (`ADR-nnnn`) it relates to, and any decisions
  it deliberately leaves open.
- Write scenarios in business language about observable behavior, not implementation.
  Use Scenario Outlines with Examples tables for variations.
- First release: only the necessary acceptance scenarios. Add broader coverage later, deliberately.
- Don't rename existing scenarios or tests just to standardize them unless asked.

## Decisions (ADRs)

- Significant design decisions get an ADR, numbered `ADR-nnnn`.
  **[GUESS]** stored under `docs/adr/`; check the project for the real location.
- Reference ADRs by number in feature files, code constants, and docs where the
  decision applies (for example `MINTING_POLICY_VERSION = "ADR-0017"`).
- If work would contradict an accepted ADR, stop and raise it. Don't silently diverge.
- Propose a new ADR when a choice has lasting consequences; don't bury it in code.

## Iterations and tracking

- Work is organized in iteration tickets `IT-nn`. **[GUESS]** tracked outside the repo;
  ask for the ticket if it isn't named.
- Keep these facts separate: a requirement being categorized, assigned to a scenario,
  implemented, and verified by passing tests. One does not imply the next.
- Status words: **Done within agreed scope**, **Partial** (say what remains),
  **Not implemented**.

## Current-state doc

- Each project keeps a current-state doc (often `CURRENT-STATE.md`) with progress,
  latest test evidence, open questions, and the next proposed action.
- Update it at the end of each slice. Keep historical results labelled as historical.
- Keep purpose (project context), structure (architecture), and progress (current state)
  in their own documents.

## Sources and provenance

- Preserve published source material unchanged. Keep project-owned interpretations,
  mappings, and generated artifacts clearly separate and linked back to their source.
- Keep source identifiers exactly as published (string ids, leading zeros, version,
  sheet, row). Don't invent replacement ids.
- Every finding or result should carry its provenance.

## Git and GraphDB

- Always say which you mean: a **Git commit** records changes in the local repository;
  a **Git push** publishes commits to GitHub; a **GraphDB transaction commit** persists
  RDF changes in GraphDB. If "commit" is ambiguous, ask.
- Authorization for one of these never authorizes the others.
- Never make a Git commit or push without explicit permission. Passing tests never
  authorize a commit, push, or deployment.
- When giving a file for Greg to apply, give the complete file, not a partial snippet.
- Don't edit read-only or synced source material.

## Progress, acceptance, and reporting

- During Throughput work, give short updates: the behavior being implemented, the
  observed RED failure, the GREEN and regression results, and any significant
  discovery, scope issue, or blocker.
- At handoff: summarize the behavior and implementation; give exact cmd commands
  runnable from the project root with the project's venv Python; report the tests
  actually run and their results; separate observed results from tests Greg still
  needs to run; name generated artifacts and remaining issues or incomplete
  scenarios; invite Greg to run the tests and give final acceptance.
- Agent-run tests are not Greg's acceptance. In Throughput mode his acceptance is
  the final step, not an intermediate gate.
- Distinguish what you ran this session from results Greg reported or historical
  results. A pass count alone isn't evidence: say which selection ran, on what state.
- Never claim something was saved, tested, or deployed without evidence.
- Explain terms by what they mean in practice.
- End every final reply about project work with a **Files changed** section: each
  file the assistant changed and why, kept separate from pre-existing or
  Greg-applied changes, with generated artifacts listed separately. If none,
  write "Files changed: None."
