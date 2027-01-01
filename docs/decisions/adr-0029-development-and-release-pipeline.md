# ADR 0029 — Establish a controlled development and release pipeline

**Status:** Proposed  
**Date:** 2027-01-01  
**Project:** UAD 3.6 Validation  
**Scope:** Development, source control, quality assurance, release approval, deployment and recovery

## Context

UAD 3.6 has reached its first release milestone. Developing the initial product and maintaining a released product are different operating responsibilities. Customers must be able to use the released validation service while new features, constraint revisions, security corrections and UI improvements are being developed.

A successful development test, a Git commit, a GitHub push, a successful Railway build and an approved production release are distinct events. None implies the success or authorization of the next event.

The project already has substantial foundations for a release pipeline:

- OTDD: feature scenarios define behavior, RED establishes the missing behavior, GREEN implements it, and regression detects unintended changes. Deterministic validation and evidence provenance remain fundamental.
- A three-phase regression runner: unattended Windows tests, native Linux tests under WSL, and interactive Windows UI tests.
- IT-100: a separate, evidence-producing hosted QA campaign against the governed agency XML and compliance specification.
- IT-101: durable request-key reconciliation through the host API.
- Environment, authorization, billing and storage isolation requirements, including IT-97 through IT-99.
- A GitHub repository, `Greg-Dynamic-Ontology/uad-3-6-validation`, whose default branch was observed to be `main` when this ADR was prepared.

This ADR defines the transition from milestone-based development to continuous integration and **controlled continuous delivery**. It does not authorize continuous, unattended deployment into production.

### Existing state and boundaries of evidence

The release milestone is reported by the project owner. The precise Git commit currently serving production, the release tag, Railway service/branch connections, configured deployment triggers, build inputs, environment bindings, backups and branch protection settings must be confirmed during adoption. This ADR does not claim those settings have already been inspected or changed.

The current scenario IT-100R19 describes two regression phases and pre-commit review. The updated runner supports three phases but that feature description still needs alignment. The revised gate location described below is a proposed governance change, not an implicit waiver of the existing requirements.

## Decision

Adopt one source repository, one integration branch and one approved release branch, with short-lived feature branches. Keep the existing production service independent of the development cycle. A release candidate is immutable and must be traceable from its Git commit through QA evidence to the production deployment.

```mermaid
flowchart TD
    A["PyCharm: feature branch / OTDD"] --> B["Focused tests GREEN"]
    B --> C["Git commit and push to feature branch"]
    C --> D["GitHub PR review / CI"]
    D --> E["develop: frozen candidate SHA"]
    E --> F["Local regression: phases 1, 2, 3"]
    E --> G["Railway QA: deploy same candidate"]
    G --> H["Hosted IT-100 coverage gate"]
    F --> I{"Both gates accepted and identity verified?"}
    H --> I
    I -->|No| J["Retain evidence; repair on development branch"]
    J --> A
    I -->|Yes| K["Explicit release approval"]
    K --> L["Fast-forward main to approved SHA"]
    L --> M["Explicit Railway production deployment"]
    M --> N{"Production identity and smoke checks OK?"}
    N -->|Yes| O["Release tag, notes and evidence record"]
    N -->|No| P["Stop / recovery or rollback"]
```

### 1. Branches and environments

| Branch / location | Purpose | Policy |
|---|---|---|
| Local `feature/IT-...` or `fix/...` | Implement a specific iteration, scenario or defect | Ordinary development commits after focused GREEN; no production deployment |
| GitHub `develop` | Integration and release candidate preparation | Reviewed pull requests; CI checks when implemented; no direct development on `main` |
| Railway QA | Exercise the integrated candidate | Deploy the pinned candidate from `develop`; hold the build fixed throughout a campaign |
| GitHub `main` | Approved production source | Advance only to an explicitly approved candidate; fast-forward only |
| Railway production | Live customer service | Deploy only the approved revision from `main`; no automatic production deployment on push |
| Git tag such as `v1.0.0` | Permanent identity of a released revision | Annotated, never moved or overwritten |

Use the existing application bases:

- QA: `https://dynamicontology.com/uad-qa`
- Production: `https://dynamicontology.com/uad`

These application bases are established in IT-100. Confirm their current routing, TLS, authentication callbacks and backing Railway services before changing anything. Do not create a new public domain or change DNS simply to introduce branching.

Use separate QA and production Railway environment/service bindings, not a shared application process or shared customer data with different URLs. Preserve the existing proven deployment topology; if the audit reveals shared data stores or unsafe routing, stop and correct the isolation before using the pipeline.

### 2. Development commits versus release approval

A Git commit is a reproducible source checkpoint, not a release authorization. Once this ADR is accepted and IT-100R19 is revised to express the distinction:

- Feature-branch checkpoints and reviewed integration commits may be created after focused acceptance tests are GREEN. RED work remains local unless an explicitly agreed development exception applies; it must not become an eligible release candidate.
- Full regression and hosted QA coverage are **independent prerequisites for production promotion**. A QA deployment is a controlled test of a candidate, not a customer release.
- The existing `review_release_evidence(...)` decision is retained as the strict release gate. Its current field `commit_allowed` is interpreted only as eligibility for the controlled release promotion once the governance/interface changes have been accepted. It must not be used as permission to push or deploy automatically.
- Until the feature and workflow are aligned and accepted, the existing R19 pre-commit requirement remains in force. No tests are weakened, removed, skipped or declared passing to accommodate the change.

Separating these permissions removes a circular dependency: GitHub/Railway need a committed candidate before it can be tested on QA, while production release must wait for the result of that testing.

### 3. Candidate and artifact identity

Freeze a release candidate before collecting release evidence. Record the full Git commit SHA, Git tree, governed source fingerprint, specification/workbook and fixture digests, dependency/build configuration and QA deployment identity. The local regression fingerprint is an additional check, not a replacement for the Git SHA or full build identity.

Local tests must exercise the clean checkout of that candidate. Hosted evidence must identify the actual QA build. A different commit, changed governed source, changed relevant runtime/build input, altered specification or replacement QA deployment invalidates affected evidence. Do not merge or rebase a candidate after approving its evidence.

Initially, Railway may build QA and production separately from the same GitHub commit. An identical SHA proves source identity, not byte-for-byte image identity. Record and compare the actual dependency versions, runtime, build recipe, validation assets and other release-relevant inputs. Do not promote where parity cannot be established. A later pipeline enhancement should build one immutable image, record its digest, test it on QA, and promote that image digest to production; this is stronger than rebuilding a tag or branch.

## Operational procedure

All terminal examples are for Windows Command Prompt, including the CMD terminal in PyCharm. Run from the UAD project root. Commands are instructions for the project owner, not actions authorized by this ADR.

### A. One-time transition — protect and identify the existing release

1. **Freeze production deployment activity.** In Railway, explicitly select the production environment and application service. Record the active deployment ID, Git SHA, current application URL, service source branch, health status and previous known-good deployment. Inspect the GitHub trigger settings. Confirm the currently running version before configuring the pipeline.
2. **Disable automatic production deployments.** Under the production service's GitHub source settings, disable automatic deployments. Railway settings changes may be staged; review the change set and any restart/redeployment implications before applying. Rehearse the setting change in QA first if uncertain. Do not inadvertently redeploy production in order to change its trigger. Recheck that the known-good production deployment remains active and that future development pushes cannot deploy it.
3. **Identify the baseline in PyCharm.** Use the Git tool window or CMD to inspect the current branch and pending changes. Do not discard or switch away from unsaved work.

   ```cmd
   git status --short
   git fetch origin
   git branch -avv
   git rev-parse origin/main
   ```

   Compare the full SHA of `origin/main` with the production deployment SHA and the source actually released. If they differ, stop and reconcile the baseline with the owner; do not reset or force-push the branch. Verify existing tags and release records. Tag the actual released revision, not whatever happens to be checked out.

   If the owner confirms the baseline is version 1.0.0, and the tag does not already exist:

   ```cmd
   git tag --list v1.0.0
   set "BASELINE_SHA="
   set /p "BASELINE_SHA=Enter the verified production commit SHA: "
   git show --no-patch --format=fuller %BASELINE_SHA%
   ```

   Only after checking the displayed commit and confirming that `v1.0.0` is unused:

   ```cmd
   git tag -a v1.0.0 %BASELINE_SHA% -m "UAD 3.6 release 1.0.0"
   git push origin refs/tags/v1.0.0
   ```

   If the tag exists, verify its target instead with `git rev-list -n 1 v1.0.0`. Never overwrite it. If approved, create the corresponding GitHub Release using that existing tag. Record any historical evidence gaps honestly.

4. **Establish the integration branch.** First check whether `develop` already exists locally or remotely. If neither exists, and the baseline reconciliation is complete, create it from the verified `origin/main`.

   ```cmd
   git switch -c develop origin/main
   git push -u origin develop
   ```

   Verify the branch exists in GitHub. If it already exists, inspect its history and use it only after confirming its relationship to `main`; do not overwrite it.

5. **Configure GitHub branch protections or rulesets.**
   - Protect `main` from force pushes and deletion; restrict ordinary updates to the authorized release operator where the repository's available rules permit it. Do not enable a PR-only merge requirement on `main` that would obstruct the exact-SHA fast-forward procedure below. Release approval is a recorded human decision, not a protection bypass. Verify the chosen rules are effective before relying on them.
   - Protect `develop` against force pushes/deletion and require PRs. Require actual CI checks when their jobs are implemented and observed running. Configure check names and require the current integration base to be tested. A skipped or cancelled job is not a passing required test.
   - With a single maintainer, record the owner's review; do not pretend self-review is independent review or impose an external-review requirement that cannot be satisfied. Add a second reviewer when appropriate.
   - Protect version tags from replacement/deletion where supported; prohibit moving any release tag by policy in all cases.
   - Verify that the GitHub repository is used only for appropriate source and release metadata. GitHub reported it as public. Never publish customer XML, database snapshots, credentials, tokens, private logs or confidential test evidence there.

6. **Configure Railway QA.** In the QA application service's source settings, connect the same repository and select `develop` as its deployment branch. Initially disable automatic QA deployment too, so the candidate can be deliberately frozen and the long IT-100 campaign cannot be interrupted by another push. Confirm that this change applies only to QA. Later QA autodeploy may be enabled under a governed candidate-freeze mechanism, with suitable GitHub Actions push workflows and Railway Wait for CI.

7. **Confirm environment isolation.** Review the identifiers and bindings, not secret values. The QA application and separate QA campaign worker must use QA-only service identities, WorkOS/application configuration, callback routes, SQLite volumes, GraphDB repositories and storage volumes, synthetic credits and non-production payment settings. Production retains its own bindings and live finances. Enforce the existing startup preflight and authorization rules. Never copy production credentials or live customer data into QA. A QA campaign runner must not submit requests to production.

8. **Accept the adoption checklist.** Verify that creating/pushing a disposable test branch causes no production deployment; observe a deliberate QA deployment from the intended branch and confirm production was unaffected. Use synthetic data only. Remove or retain the disposable branch according to the project owner's decision. Record observed results and any remaining configuration work.

### B. Daily development in PyCharm

1. In the PyCharm branch selector, verify that the active branch is not `main`. Review current changes, synchronize the integration branch, and create a feature branch named for the agreed iteration. The following is an example name, not an assignment of a new iteration number.

   ```cmd
   git status --short
   git switch develop
   git pull --ff-only origin develop
   git switch -c feature/next-ui-iteration
   ```

2. Define the feature/scenario behavior first. Follow the existing OTDD development flow and AGENTS.md learning/throughput authorization boundaries.
3. Write the RED test and observe its intended failure; implement the smallest GREEN change. Run focused tests and relevant regression tests. Keep relevant warnings and expected skips visible.
4. In PyCharm's Commit tool window, inspect each changed file and its diff. Use the project owner's explicit file selection; avoid blanket staging, generated regression outputs, nested project copies, virtual environments, local databases and secrets.
5. Commit the coherent GREEN change with its feature/scenario identifier in the message, e.g. `IT-XXXR1S1: describe observable behavior`, and push the feature branch. PyCharm's Git Push action or the equivalent CMD command may be used:

   ```cmd
   git push -u origin feature/next-ui-iteration
   ```

6. On GitHub, open a pull request with **base `develop`** and the feature branch as the compare branch. Record the scenario, RED/GREEN results, relevant regression, changed ontology/specification assets, migration or security implications and unresolved limitations. Review the diff and actual CI results. Merge into `develop` only when the integration checks and review are satisfactory. A PR merge here is not a production release.
7. Synchronize PyCharm's `develop` with the remote and begin the next feature from it. Do not reuse an old branch with stale development history without reconciling it.

### C. Freeze and test a release candidate

When the owner selects changes for the next release, pause integration merges and keep the QA deployment frozen until the release decision is complete.

1. In PyCharm, verify a clean worktree and synchronize `develop`.

   ```cmd
   git status --short
   git switch develop
   git pull --ff-only origin develop
   git rev-parse HEAD
   git rev-parse origin/develop
   git rev-parse "HEAD^{tree}"
   ```

   The two commit SHAs must match. Record both the commit and its tree identity. No untracked or ignored source/configuration changes may influence the build. Legitimate local evidence and environment-specific configuration remain outside the release source.

2. Keep UAD and local GraphDB available in the designated development/test environment. Complete the three-phase regression with the updated runner and launchers. Run these separately from Local (3) in PyCharm, waiting for GREEN before each next phase.

   | Phase | CMD command | Required result |
   |---|---|---|
   | 1 | `run-regression-phase-1.bat` | Unattended Windows regression; exit 0 |
   | 2 | `run-regression-phase-2.bat` | Native Linux cases under Ubuntu WSL; all required cases pass; exit 0 |
   | 3 | `run-regression-phase-3.bat` | Interactive Windows tests; replenish two development credits first; all assigned cases pass; exit 0 |

   The coordinator partitions the collected eligible tests across the three phases, retains the source fingerprint and run ID, and seals the actual logs. Do not run overlapping regressions, edit the candidate or modify launcher files between phases. Preserve the three phase logs and `regression-partition.ttl`.

   Perform the independent, read-only review:

   ```cmd
   .venv\Scripts\python.exe -B regression_phase_runner.py --verify-precommit
   ```

   Require `status: GREEN`, `accepted: true`, three zero phase exit codes, combined exit zero, exact eligible-test coverage and required workflows, including native Linux protection, customer validation, billing, access denial and sign-out.

   If a required phase is deferred, including Phase 3 during the UI iteration, record **incomplete regression**. Development may continue under the accepted development policy; production promotion is not permitted by partial results. If evidence is failed, missing, stale, inconsistent or altered, preserve it and follow the runner's fresh Phase 1 procedure after correcting the cause.

### D. Deploy the candidate to Railway QA

The hosted QA gate may be performed in parallel with local release regression only when the test resources are genuinely independent; otherwise use the sequential procedure.

1. In Railway, select the **QA** environment and application service. Confirm the source repository and trigger branch are `develop`. Confirm the latest remote commit is still the recorded candidate. Use the service's manual deployment action (Railway documents **Deploy Latest Commit** in the command palette). Never deploy the latest commit if it is not the approved QA candidate.
2. Inspect build and deployment details. Verify the actual deployed SHA against the recorded candidate; use Railway deployment metadata, including the Git commit SHA when available. Capture deployment ID, application build ID, validation specification, dependency/runtime identity and time. A successful Railway build is not synonymous with application readiness.
3. Wait for successful application startup, GraphDB and storage preflight, and the configured health check. Smoke-test QA route/base navigation, authentication and environment isolation with authorized synthetic activity. If routing or identity does not match, stop.
4. Run the existing IT-100 hosted QA campaign using the dedicated Railway worker and governed fixture inventory. Target **only** `https://dynamicontology.com/uad-qa`, with the authorized scoped QA service identity and synthetic credits. Verify the worker's own build/configuration and exclusive campaign ownership. Require the current approved workbook, constraint mapping, source matrix and expected derivations.
5. Complete the hosted pilot and select the campaign delay from measured end-to-end data (IT-100R12; ADR 0029). The workstation's timings do not stand in for hosted measurements. The worker submits one file at a time, reconciles lost responses through the host API, and retains auditable outcomes and checkpoints. Do not redeploy the QA application or change the candidate while the campaign runs.
6. Review the final coverage report. Require 100% of required applicable cases passing for the same candidate/build and specification, complete traceability, explicitly approved exclusions reported separately, and no missing, blocked, failed, unimplemented or mismatched required cases. A passing pilot is not the full campaign.

### E. Make the release decision

The release reviewer must have all of the following:

- A frozen candidate SHA and traceable source/build identity; no intervening changes.
- GREEN, sealed three-phase regression evidence for that candidate.
- PASS, complete hosted IT-100 coverage evidence for that QA build and specification.
- Verified isolation, security and billing behavior, and a reviewed migration/recovery plan.
- An explicit release authorization by the project owner.

Perform the two independent evidence reviews outside pytest. Use the existing `verify_precommit_evidence` and `review_release_evidence` functions with real evidence for the candidate and the actual `hosted_coverage_inputs`; do not substitute a supplied PASS label or the local regression CLI for hosted verification. The currently available CLI verifies local regression only. Require `regression_status: GREEN`, `hosted_coverage_status: PASS` and `commit_allowed: true` from the combined reviewer, with no unresolved candidate/evidence mismatch. A dedicated operational combined-gate CLI or GitHub check is not yet assumed to exist.

Both gates are mandatory; neither compensates for failure of the other. Record the candidate SHA, regression run ID and manifest/log digests, QA build/deployment ID, specification/fixture version, coverage decision, reviewed exclusions, approval identity and UTC time. Use private evidence storage with access control and retention; publish only sanitized release metadata. Preserve structured evidence in RDF where the existing project model supports it.

### F. Promote exactly the approved source and deploy to production

1. Verify no changes to the candidate since approval. Confirm production autodeploy is disabled, the existing production service is healthy, the previous deployment is restorable, and the release window is acceptable.
2. Prepare environment-specific backups and the data/schema change plan. Back up and verify restorability of the authoritative SQLite ledger/database, required GraphDB data and relevant configuration; do not expose secrets in a release record. Review backward compatibility and migrations in QA. Do not launch a migration against production to discover whether it works. Use a maintenance window if necessary; attached volumes can require downtime during redeployment.
3. Advance `main` to the **exact approved candidate commit**, without a squash, rebase or new merge commit. This avoids validating one SHA and deploying another. From a clean CMD worktree with the candidate already fetched:

   ```cmd
   git fetch origin
   set "CANDIDATE_SHA="
   set /p "CANDIDATE_SHA=Enter the explicitly approved full candidate SHA: "
   git show --no-patch --format=fuller %CANDIDATE_SHA%
   git rev-parse origin/develop
   git merge-base --is-ancestor origin/main %CANDIDATE_SHA%
   echo %ERRORLEVEL%
   ```

   Stop unless the displayed commit equals the approved SHA, the frozen `origin/develop` revision matches it (normal release), and the ancestry check returns 0. The final approval is permission to execute the following single ref update; it is not permission to force-push.

   ```cmd
   git push origin %CANDIDATE_SHA%:refs/heads/main
   git fetch origin
   git rev-parse origin/main
   ```

   Confirm the remote `main` SHA is the approved SHA. A non-fast-forward rejection or a protection failure is a stop condition. Do not bypass safeguards to make the push succeed. Resolve any divergence in development and collect new evidence. If PR-only promotion is adopted later, its actual merge commit must be tested and approved before it is deployed.

4. In Railway, explicitly select the **production** application service and verify the connected branch is `main`, the pending source revision is the approved SHA, and QA bindings have not been copied into production. Manually select **Deploy Latest Commit** only after confirming that the branch still points to the approved SHA. Do not use an unreviewed local upload, change the trigger branch, or deploy an arbitrary dirty working tree.
5. Observe the production build, deployment ID and application startup. Verify the deployed commit and governed build inputs; compare with the approved QA candidate. Confirm production health, correct routing at `https://dynamicontology.com/uad`, expected application base, production authorization context, correct storage connections and preserved data. If any identity or health check fails, treat the release as failed and initiate recovery.
6. Perform minimal production smoke checks that are safe for real customers. Do not run the IT-100 QA campaign against production, manufacture paid transactions, consume customer credits or sweep customer data as a test. Monitor errors, availability, latency and business/QA metric separation after deployment.
7. After verification, assign the next approved version tag to the exact production SHA and create the GitHub Release with that existing tag. For example, if the owner approves version 1.1.0 and no such tag exists:

   ```cmd
   git tag --list v1.1.0
   git tag -a v1.1.0 %CANDIDATE_SHA% -m "UAD 3.6 release 1.1.0"
   git push origin refs/tags/v1.1.0
   ```

   Check for an existing tag before tagging; do not move it. The example version is not a decision about the next release's numbering. Publish a GitHub Release from that tag with user-visible changes, compatibility notes, sanitized evidence references and known limitations. Record the verified production deployment ID and rollback target privately. Resume integration work only after closing the release decision.

### G. Failure, rollback and hotfixes

- **Development or QA failure:** Keep the released production service unchanged. Preserve failed evidence. Correct the defect on a development branch, review and merge the change, freeze a new candidate, and repeat the affected gates. Do not relabel earlier evidence.
- **Production deployment failure:** Stop further promotions. Inspect deployment logs and determine whether the previously healthy deployment is still serving. If necessary, use Railway's deployment-history rollback to the recorded previous known-good deployment, subject to its retention and compatibility. Verify the resulting SHA, configuration, route, health and ledger visibility. Railway code rollback is not a database rollback; do not blindly restore a volume or discard transactions made after a backup. A data recovery decision requires explicit authorization, reconciliation and audit.
- **Source control after rollback:** Record the actual serving revision separately from the advanced `main` branch. Do not rewrite branch history or move release tags. Freeze release activity until a reviewed revert or fixed descendant is reconciled through QA and approved.
- **Urgent hotfix:** Branch from the confirmed released production SHA (not unfinished development), fix by OTDD, and push the hotfix branch. Arrange a controlled QA deployment of that exact branch using QA-only bindings; suspend the normal QA candidate first. Apply both release gates, then promote the approved fast-forward descendant. If `main` has advanced beyond the deployed revision after a rollback, reconcile the history before promotion. Merge the fix back into `develop` through review and restore QA's normal branch connection. A hotfix does not create a blanket exception to release evidence; restoration of the previous known-good release is the immediate recovery path.

## Automation roadmap

Start with the explicit operator-controlled pipeline above. Do not automate an unverified process or connect production credentials to general CI jobs.

| Increment | Deliverable | Acceptance |
|---|---|---|
| 1 — manual controlled delivery | Accept revised R19/methodology through OTDD, confirm baseline, configure branches and environment triggers, document the operator runbook | A feature push cannot change production; QA deploys the selected SHA; both gates independently block incomplete evidence |
| 2 — continuous integration | GitHub Actions on PRs to and pushes of `develop`; run isolated deterministic tests, security checks and native Linux tests; publish actual statuses and safe artifacts | A failing or missing required check blocks integration; no production credentials; Linux tests truly execute |
| 3 — release evidence automation | BDD/TDD for automated execution of the combined, candidate-bound release decision and governed evidence retention | Missing/failed/altered evidence, wrong build or skipped required phase blocks production approval; human UI gate remains explicit until replaced by verified tests |
| 4 — immutable artifact promotion | Reproducible dependency lock/build manifest; build a single release artifact and identify it by digest; deploy the same artifact to QA and production with separate configuration | Actual artifact identity verified at both destinations; a different or unverified digest cannot be promoted |
| 5 — controlled deployment automation | Authenticated, environment-scoped release job and explicit approval; validated health/recovery procedures | CI can prepare a release but cannot deploy to production without the recorded gates and authorization |

GitHub Actions and Railway Wait for CI are useful safeguards, but a platform workflow success does not by itself enforce UAD's manual UI and hosted coverage gates. Railway's documented check-suite behavior includes cases such as skipped/neutral workflows; the explicit UAD gate is therefore retained even after CI is introduced.

## Alternatives considered

| Alternative | Reason not selected |
|---|---|
| Continue development directly on `main` with production autodeploy | Exposes customers to unapproved development checkpoints. |
| Fully automated production delivery on every successful CI build | Does not establish the required hosted coverage, candidate identity, human UI evidence and explicit release authorization. |
| Separate repositories for development and production | Increases synchronization risk and weakens traceability of source and ontology artifacts. |
| Long-lived branches for every subsystem | Adds unnecessary integration complexity for the present project/team. |
| A sophisticated image-based pipeline immediately | Desirable end state, but requires verified build, registry and deployment infrastructure. Introduce incrementally rather than delay safe development. |

## Consequences

- Frequent development checkpoints no longer need to represent production-ready releases once the governance transition is accepted.
- The production endpoint remains stable while new work is developed and tested elsewhere.
- A tested candidate has a durable source identity, a separately verified local regression and hosted QA campaign, and a traceable promotion decision.
- The owner must schedule long-running QA campaigns and final UI tests, maintain QA/production isolation, retain evidence and perform deliberate release actions. A failed gate costs time but protects customers and confidence in validation results.
- Two GitHub-based builds may not be byte-identical; pinning and artifact promotion remain necessary improvements.
- Existing feature specifications, scenario tests, operational methodology and release-review naming must be synchronized with the accepted three-phase policy. Until verified, the current tests and gate requirements remain authoritative.
- This ADR does not change any source code, Git branch, tag, GitHub rule, Railway setting, deployment, domain or data.

## Acceptance and operational prerequisites

Before declaring the new pipeline operational, the owner must verify:

- [ ] The released baseline and tag identify the actual production deployment.
- [ ] Production automation is disabled and an ordinary feature push cannot deploy production.
- [ ] QA and production source selection, routing, service identities, storage and financial resources are isolated.
- [ ] Integration branch and release-branch controls are effective, including exact-SHA promotion.
- [ ] The three-phase runner works end-to-end on the real Windows/WSL workstation.
- [ ] IT-100R19, the release reviewer and OTDD methodology reflect the agreed distinction between development checkpoints and production approval, with three mandatory regression phases.
- [ ] A deliberate QA deployment and hosted campaign can be attributed to the frozen candidate.
- [ ] Both gates block an incomplete release; there is no implicit production authorization.
- [ ] Backup/restore and previous-release recovery have been rehearsed safely outside production.
- [ ] The first controlled production promotion is explicitly authorized and independently verified.

## References

**Project authorities:** AGENTS.md; docs/methodology/otdd-development-flow.md; IT-97, IT-98, IT-99; IT-100 (especially R8–R10, R12–R17 and R19); IT-101; regression_phase_runner.py and the three regression launchers; ADR 0029 (logical correctness versus operational performance).

**Repository:** [Greg-Dynamic-Ontology/uad-3-6-validation](https://github.com/Greg-Dynamic-Ontology/uad-3-6-validation).

**Product documentation** (consulted 2027-01-01; product behavior is documented, not a statement about the owner's live configuration):

- [PyCharm: Manage Git branches](https://www.jetbrains.com/help/pycharm/manage-branches.html)
- [GitHub: Creating rulesets for a repository](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository)
- [GitHub: Managing releases](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)
- [Railway: Controlling GitHub autodeploys](https://docs.railway.com/deployments/github-autodeploys)
- [Railway: Environments](https://docs.railway.com/environments)
- [Railway: Services and source configuration](https://docs.railway.com/services)
- [Railway: Variables reference](https://docs.railway.com/variables/reference)
- [Railway: Health checks](https://docs.railway.com/deployments/healthchecks)
- [Railway: Deployment actions and rollback](https://docs.railway.com/deployments/deployment-actions)
- [Railway: Volume backups](https://docs.railway.com/volumes/backups)

## Governing principle

**Develop continuously. Release deliberately. Deploy only what has been approved and verified.**
