@IT-100
Feature: Verify deployed UAD constraints against every applicable agency XML occurrence
  As a release reviewer
  I want reproducible positive and negative evidence for each applicable constraint
  So that I can identify validation regressions before approving a deployment

  # IT-97 service authorization, IT-98 payment isolation, IT-99 Railway environments.
  # Target only https://dynamicontology.com/uad-qa. Production is out of scope.
  # A separate Railway worker drives the normal hosted validation workflow.
  # Automated acceptance uses isolated fixtures, a fake clock and a simulated host.
  # Never start a deployed campaign or the regression suite from a pytest case.
  # Rules 11 and 12 leave the configured delay n in seconds to the operator.

  @IT-100R1
  Rule: Inventory the published agency workbook before generating the suite

    @IT-100R1S1
    Scenario: Inventory the published compliance workbook
      Given the active published Appendix H-1 workbook and rule worksheet selected by config/configuration.ttl
      When the generator inventories the rule worksheet without any CSV input
      Then it records the workbook path, SHA-256 digest, worksheet, physical row numbers and raw identifiers
      And it preserves rule logic, paths, severity, limits and all other governed fields
      And it reports blank and repeated identifiers without dropping or merging their rows

    @IT-100R1S2
    Scenario: Block an ambiguous rule set
      Given an unresolved workbook discrepancy, blank identifier or repeated identifier
      When release generation is requested
      Then the affected rows and reason are reported
      And no release suite is published until an approved mapping resolves their disposition

    @IT-100R1S3
    Scenario: Freeze the approved specification
      Given each input row has a reviewed disposition and each distinct constraint has a stable key
      When the approved revision is selected
      Then the manifest identifies the workbook digest, worksheet, mapping revision and included constraint keys
      And changing an input invalidates the approval for the changed revision

  @IT-100R2
  Rule: Cross every reconciled constraint with every agency source identity

    @IT-100R2S1
    Scenario: Preserve both agencies even for byte-identical XML
      Given the current inventory of 12 Fannie Mae and 12 Freddie Mac samples
      When two samples have the same content digest
      Then all 24 source identities retain agency, relative path, version and digest
      And each identity has its own baseline and coverage results

    @IT-100R2S2
    Scenario: Account for the entire matrix
      Given C approved constraints and F inventoried source identities
      When the planner evaluates applicability before generating variants
      Then there are exactly C times F distinct constraint and source pairs
      And each pair records matching occurrences, a reviewed reason for non-applicability or a blocking reason
      And an unresolved path cannot be counted as NOT APPLICABLE

  @IT-100R3
  Rule: Isolate each target constraint from pre-existing findings

    @IT-100R3S1
    Scenario: Establish an unchanged baseline for each source
      Given an original agency XML and the candidate build
      When the original is validated without modification
      Then the suite records its finding identifiers, severity, affected paths and occurrence counts
      And unavailable baseline evidence blocks dependent comparisons

    @IT-100R3S2
    Scenario: Change only the target condition
      Given a baseline with an unrelated finding
      When one derived XML is built for a target constraint
      Then the recorded XML difference contains only the approved target edits
      And the unrelated finding must be preserved
      And a new unexpected finding or a missing expected finding fails the case

    @IT-100R3S3
    Scenario: Repair an existing target violation
      Given the baseline already violates the target at one occurrence
      When the valid variant corrects that occurrence
      Then only the expected target finding disappears
      And an unchanged invalid baseline cannot masquerade as a newly induced failure

  @IT-100R4
  Rule: Test each matching XML occurrence in its own context

    @IT-100R4S1
    Scenario: Exercise repeated comparables independently
      Given a constraint matches the same data point in three comparable properties
      When the planner enumerates tests
      Then it creates three distinct occurrence keys per applicable variant
      And each file changes just the selected occurrence while preserving the other two

    @IT-100R4S2
    Scenario: Resolve qualified paths instead of matching local names
      Given elements with the same local name under different parents or namespaces
      When the approved XPath and context predicates are evaluated
      Then only the intended elements or attributes are selected
      And evidence retains the namespace bindings and indexed source path

  @IT-100R5
  Rule: Derive expected outcomes independently from the specification

    @IT-100R5S1
    Scenario Outline: Generate applicable variants for each supported occurrence
      Given a reviewed specification defining <condition>
      When the generator produces the <variant> case
      Then the expected target outcome is <outcome>
      And expected findings are defined before UAD runs without calling its constraint evaluator

      Examples:
        | condition              | variant                         | outcome           |
        | allowed values         | allowed value                   | no target finding |
        | allowed values         | disallowed value                | target finding    |
        | required data          | remove the required data point  | target finding    |
        | inclusive minimum      | exactly the minimum             | no target finding |
        | inclusive minimum      | one permitted step below        | target finding    |
        | inclusive maximum      | exactly the maximum             | no target finding |
        | inclusive maximum      | one permitted step above        | target finding    |
        | exclusive minimum      | exactly the minimum             | target finding    |
        | exclusive maximum      | exactly the maximum             | target finding    |
        | conditional requirement | condition true and data present | no target finding |
        | conditional requirement | condition true and data missing | target finding    |
        | conditional requirement | condition false and data missing | no target finding |

    @IT-100R5S2
    Scenario: Prevent false passes
      Given the expected finding includes a rule key, message ID, severity and occurrence
      When UAD returns a different finding or a generic parsing error
      Then the negative case fails even if UAD rejected the report
      And a valid case must reach the intended validation stage

    @IT-100R5S3
    Scenario: Retain unsupported cases
      Given an applicable rule has no implemented generator or no unambiguous expected outcome
      When the suite is planned
      Then missing generator support is NOT IMPLEMENTED and unresolved expectations are BLOCKED
      And neither counts as a passing or inapplicable test

  @IT-100R6
  Rule: Report synthetic missing-data coverage separately

    @IT-100R6S1
    Scenario: Exercise a conditional point absent from the original
      Given a required child is absent but its parent context can be constructed faithfully
      When the generator creates a synthetic prerequisite and paired present and missing variants
      Then it records prerequisite edits separately from the target change
      And synthetic cases do not increase the original occurrence count

    @IT-100R6S2
    Scenario: Avoid inventing unsupported contexts
      Given the source has no matching point and applicability cannot be determined
      When the generator cannot construct a valid context from the specification
      Then it records BLOCKED with the missing prerequisite
      And a proven irrelevant context instead records NOT APPLICABLE with its reason

  @IT-100R7
  Rule: Publish traceable RDF from authoritative SQLite records

    @IT-100R7S1
    Scenario: Trace a result to its source and specification
      Given a planned case and a completed execution
      When a reviewer follows the derived QA RDF relationships
      Then the case links to agency, source digest, rule key, spreadsheet row, XPath, occurrence and variant
      And the execution links to run ID, build, submission ID, expected and observed findings and outcome
      And no report payload or credential is published in RDF

    @IT-100R7S2
    Scenario: Recover a failed projection
      Given QA GraphDB is unavailable when the runner stores a result
      When SQLite commits the result and pending publication together
      Then submission completion remains recoverable without resubmitting XML
      And repeated synchronization after recovery produces one logical execution record

  @IT-100R8
  Rule: Exercise the deployed QA validation workflow

    @IT-100R8S1
    Scenario: Validate through the hosted customer path
      Given authorized synthetic fixtures and an approved QA build
      When the runner submits a case to https://dynamicontology.com/uad-qa
      Then the request uses the ordinary submission, credit and validation services
      And the returned result is correlated to the submitted case without a local evaluator shortcut

    @IT-100R8S2
    Scenario Outline: Refuse an unsafe destination
      Given the configured target or a redirect resolves to <destination>
      When the runner prepares to send XML or credentials
      Then it stops before sending either to that destination
      And the run records a blocked target check

      Examples:
        | destination                                |
        | https://dynamicontology.com/uad            |
        | https://dynamicontology.com/uad-qa-preview |
        | http://dynamicontology.com/uad-qa          |
        | https://unapproved.invalid/uad-qa          |

  @IT-100R9
  Rule: Require complete evidence before approving deployment

    @IT-100R9S1
    Scenario: Approve complete applicable coverage
      Given at least one applicable case remains after reviewed exclusions
      When 100 percent of required cases pass against the same candidate and specification
      Then the coverage gate passes only with a complete source matrix and traceable evidence
      And the report lists every exclusion with scope, rationale, approver and approval date
      And exclusions are counted separately from passes

    @IT-100R9S2
    Scenario Outline: Block an unsupported readiness claim
      Given the coverage report contains <gap>
      When the deployment decision is requested
      Then the gate remains closed and identifies the affected pair or case

      Examples:
        | gap                         |
        | a failed required case      |
        | a blocked required case     |
        | a missing occurrence        |
        | an unimplemented rule       |
        | an unapproved exclusion     |
        | results from another build  |
        | no executable coverage      |

  @IT-100R10
  Rule: Generate reproducible immutable test artifacts

    @IT-100R10S1
    Scenario: Rebuild an identical suite
      Given identical source digests, approved rules, generator version and generation settings
      When generation runs twice in separate output locations
      Then case IDs, ordered case manifests, XML digests and expected findings match
      And all original XML and spreadsheet digests remain unchanged

    @IT-100R10S2
    Scenario: Preserve earlier evidence after a specification change
      When a revised constraint or XML sample is approved and regenerated
      Then a new versioned manifest records the changed inputs and affected cases
      And prior files and results remain available without counting stale results as current

  @IT-100R11
  Rule: Send one file at a time and wait n seconds after receiving its final result

    @IT-100R11S1
    Scenario: Configure pacing separately from fixture generation
      Given no default delay has been approved
      When an operator starts a run
      Then the runner requires an explicit finite nonnegative number n in seconds
      And records n in the run configuration without regenerating XML
      And missing, negative or nonnumeric input prevents the first submission

    @IT-100R11S2
    Scenario: Keep at most one outstanding validation
      Given file M has been submitted
      When an acknowledgement, polling response or unrelated result arrives
      Then the runner waits for the correlated final result for M
      And neither the delay timer nor submission M+1 starts

    @IT-100R11S3
    Scenario Outline: Measure from receipt rather than dispatch or server completion
      Given M was sent at second 0 and completed on the host at second 6
      And the runner receives the correlated final result at second 8
      When the configured delay is <n> seconds and another file is ready
      Then the earliest permitted dispatch of M+1 is second <earliest>
      And M+1 is sent once only after M is durably recorded and execution is enabled

      Examples:
        | n   | earliest |
        | 0   | 8        |
        | 1   | 9        |
        | 2.5 | 10.5     |
        | 10  | 18       |

    @IT-100R11S4
    Scenario: Pause during a delay
      Given the operator pauses after receiving M but before its next eligible dispatch time
      When the operator resumes
      Then dispatch waits until both resume and the original deadline have occurred
      And no elapsed intervals cause a burst of submissions

    @IT-100R11S5
    Scenario: Recover across a restart
      Given a durable checkpoint contains the case key, receipt time and next eligible dispatch time
      When the worker restarts
      Then it skips completed cases and honors the remaining delay
      And any in-flight submission lacking a final result is reconciled by its stable request key before continuing
      And uncertainty pauses the run without resending or starting another case

    @IT-100R11S6
    Scenario: Record the timing evidence for each file
      When the runner receives a correlated final result
      Then it records UTC send and receipt timestamps, elapsed time, configured delay, result and case ID
      And a duplicate delivery cannot reset the receipt time or cause another dispatch

    @IT-100R11S7
    Scenario: Continue after a constraint mismatch
      Given M returns a final result different from its expected findings
      When the runner records FAIL
      Then it retains the discrepancy and applies the same post-receipt delay before M+1
      And the campaign remains ineligible for a passing release decision

    @IT-100R11S8
    Scenario: Pause safely when the host is unavailable
      Given a submission times out before the runner receives a final result
      When the host becomes unreachable
      Then the runner pauses and performs only bounded health and status checks
      And recovery requires resolving the outstanding case before starting its post-receipt delay

    @IT-100R11S9
    Scenario: Finish an unattended campaign without an extra delay
      Given the worker continues overnight without an operator session
      When the last result is received and recorded
      Then the run closes without waiting another n seconds
      And no further file is submitted

    @IT-100R11S10
    Scenario: Estimate progress from the remaining intervals
      Given 3 sequential files each take 8 seconds from send to receipt and n is 2
      When the runner estimates an uninterrupted campaign before dispatch
      Then it displays 28 seconds for 3 validations and 2 delays
      And progress updates after each result using measured durations and remaining waits

  @IT-100R12
  Rule: Measure deployment performance before the full campaign

    @IT-100R12S1
    Scenario: Benchmark the hosted QA build
      Given the approved 24 agency originals and an explicit pilot delay
      When each source is submitted once using the same sequential pacing rule
      Then the runner records 24 separate end-to-end measurements for a complete pilot
      And timing includes upload and result delivery but excludes the post-result delay
      And incomplete pilots identify missing measurements without inventing durations

    @IT-100R12S2
    Scenario: Choose the campaign interval using measured data
      Given a complete pilot on the intended Railway build
      When the operator reviews the pilot
      Then the report shows count, minimum, maximum, mean, median and 95th percentile
      And the estimate uses file count times mean duration plus one fewer delay than files
      And the chosen campaign delay and pilot history are retained by build and environment
      And workstation timings are not substituted for hosted measurements

  @IT-100R13
  Rule: Run independently on Railway

    @IT-100R13S1
    Scenario: Keep execution independent of the workstation
      Given the runner is a separate Railway worker with durable QA checkpoints and a versioned fixture library
      When the initiating workstation is shut down
      Then the worker continues submitting cases and recording results
      And it does not require a local file share, browser or interactive WorkOS session

    @IT-100R13S2
    Scenario: Prevent overlapping workers after redeployment
      Given two worker instances attempt to own the same active campaign
      When one acquires exclusive dispatch ownership
      Then only that owner may submit files
      And a replacement reconciles durable state before taking over
      And the worker has no direct write access to the UAD application database

  @IT-100R14
  Rule: Classify submissions using the authenticated identity and environment

    @IT-100R14S1
    Scenario Outline: Record the server-derived origin
      Given the server authenticates <actor> in <environment>
      When the authorized submission is accepted
      Then SQLite records origin <origin> with the submission and actor reference
      And the derived RDF preserves that classification

      Examples:
        | actor                          | environment | origin          |
        | customer                       | production  | CUSTOMER        |
        | manual QA tester               | QA          | QA_MANUAL       |
        | deployment runner service      | QA          | DEPLOYMENT_TEST |
        | regression harness service     | test        | REGRESSION_TEST |
        | developer using local fixtures | development | DEVELOPER_TEST  |

      @IT-100R14S2
    Scenario: Prevent a billing bypass
      Given a production customer submits XML labeled DEPLOYMENT_TEST in headers or content
      When the server determines the submission origin
      Then the supplied label grants no test privileges or billing exemption
      And any accepted submission remains CUSTOMER under normal billing rules

  @IT-100R15
  Rule: Limit the dedicated service identity to authorized QA activity

    @IT-100R15S1
    Scenario: Grant scoped runner access
      Given UAD_DEPLOYMENT_TEST_RUNNER has an active QA service grant
      When it submits a synthetic case and retrieves its own result
      Then it can compare findings and record statistics for its assigned campaign
      And its actions are audited independently of the human initiating the run

    @IT-100R15S2
    Scenario Outline: Deny privileged service operations
      Given the deployment runner service identity
      When it attempts to <operation>
      Then authorization fails before protected data is disclosed or changed

      Examples:
        | operation                         |
        | submit to production              |
        | read another account's reports    |
        | change validation constraints     |
        | initiate a live payment           |
        | use a revoked QA grant            |
        | grant itself more permissions     |

  @IT-100R16
  Rule: Preserve credit accounting without real financial consequences

    @IT-100R16S1
    Scenario: Exercise the ordinary credit lifecycle with synthetic QA credits
      Given a funded synthetic QA account
      When a billable new cycle and a covered resubmission are processed
      Then QA records one synthetic debit and no extra resubmission debit
      And production balances, invoices, refunds and payouts are unchanged
      And the runner has no live Stripe credentials

    @IT-100R16S2
    Scenario: Do not treat an unfunded submission as a validation outcome
      Given insufficient QA credits for the next billable case
      When submission is refused
      Then the run is blocked pending authorized QA replenishment
      And no customer balance, live purchase or false constraint failure is created

  @IT-100R17
  Rule: Keep test reporting separate from customer operations

    @IT-100R17S1
    Scenario: Drill down from agency coverage to evidence
      When the reviewer opens the constraint by source matrix
      Then each pair links to its occurrences, variants, baseline, expected findings and actual findings
      And the summary distinguishes PASS, FAIL, NOT APPLICABLE, BLOCKED and NOT IMPLEMENTED
      And pending cases, approved exclusions and synthetic contexts are shown separately
      And reported totals reconcile to the manifest without counting retries twice

    @IT-100R17S2
    Scenario: Separate business and QA metrics
      Given the reporting inputs contain customer and test submissions
      When customer volume, revenue and production latency are calculated
      Then all test origins are excluded from customer metrics
      And authorized reviewers can inspect separate QA timing and failure history by build

  @IT-100R18
  Rule: Control the campaign remotely with audited commands

    @IT-100R18S1
    Scenario: Monitor and pause from another workstation
      Given an operator with explicit campaign control permission
      When the operator opens the active run and requests pause
      Then the display shows the current case, counts, last result, delay and estimated completion
      And no new file is sent while paused
      And an outstanding result is recorded before a paced resume

    @IT-100R18S2
    Scenario: Terminate without losing evidence
      When an authorized operator terminates an active run
      Then future dispatch stops and completed results are retained
      And any outstanding submission is reconciled without starting another
      And remaining cases stay incomplete and the terminated run cannot resume
      And the command, actor, time and outcome are audited

    @IT-100R18S3
    Scenario: Protect remote controls
      When a user without campaign access attempts to inspect or control a run
      Then no campaign details are disclosed and no state changes
      And successful and denied control attempts are audited

  @IT-100R19
  Rule: Require two-phase regression independently of the hosted campaign

    @IT-100R19S1
    Scenario: Verify pre-commit evidence outside the running test suite
      Given the focused IT-100 automated cases passed under docs/methodology/otdd-development-flow.md
      When the reviewer checks regression-phase-1.log, regression-phase-2.log and regression-partition.ttl
      Then run-regression-phase-1.bat completed GREEN before run-regression-phase-2.bat
      And both phases and the combined execution exited with code 0 for one unchanged candidate and run ID
      And each eligible test started and finished exactly once in its assigned phase
      And authorized customer validation, billing, access denial and sign-out remain verified

    @IT-100R19S2
    Scenario: Reject incomplete evidence
      Given missing, mismatched, duplicated, skipped required or failed regression evidence
      When the reviewer considers a passing deployment campaign
      Then the campaign cannot replace regression and commit remains blocked
      And the artifacts are retained before restarting with a fresh Phase 1
      And passing regression alone cannot substitute for the hosted coverage gate
