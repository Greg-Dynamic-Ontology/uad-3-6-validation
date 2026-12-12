@IT-87
Feature: Cover an initial appraisal validation and ten resubmissions with one credit
  As an authorized customer-account validator
  I want one credit to cover an appraisal report as it changes
  So that I can validate at completion or throughout report preparation

  # New iteration recording the clarified credit policy.
  # Supersedes IT-68's initial-plus-nine / ten-total allowance with
  # initial-plus-ten / eleven-total completed paid UAD validations.
  # Preserves IT-68 debit timing, free schema checks, service-failure handling,
  # authorization, explicit entitlement linkage, and duplicate protection.
  # Preserves IT-25 and IT-66 closed-cycle history and successor-cycle behavior.
  # Retains IT-77's schema gate for each exact submitted XML version.
  # Earlier feature, test, code, and setup files remain historical records.
  # Existing evidence may be reused through explicit traceability.
  # Address fingerprinting below is a proposed identity safeguard:
  # a property address alone does not uniquely identify an appraisal report.
  # This iteration does not automatically recalculate historical entitlements.
  # Any migration of earlier entitlements requires an explicit separate decision.

  Background:
    Given the caller has current validation permission for the owning account
    And the server governs credit debits and allowance usage
    And an entitlement explicitly identifies one appraisal report and its subject property
    And revised submissions explicitly reference that account-owned entitlement
    And each submission retains its own identity and XML content hash

  @IT-87R1
  Rule: One credit covers the initial validation and ten resubmissions

    @IT-87R1S1
    Scenario: Establish an eleven-validation entitlement
      Given a new appraisal validation is eligible for paid execution
      And the account has an available credit
      When the first paid execution is authorized under the existing debit policy
      Then exactly one credit is debited
      And the recorded entitlement identifies the IT-87 policy
      And it covers one initial completed validation and ten completed resubmissions
      And a retry of that authorization does not create another debit or entitlement

    @IT-87R1S2
    Scenario Outline: Count completed validations against the eleven-validation limit
      Given an IT-87 entitlement has <completed_before> completed paid validations
      When the next authorized attempt returns a completed actionable UAD result
      Then the completed count is <completed_after>
      And the remaining included validations are <remaining>
      And no additional credit is debited

      Examples:
        | completed_before | completed_after | remaining |
        | 0                | 1               | 10        |
        | 1                | 2               | 9         |
        | 9                | 10              | 1         |
        | 10               | 11              | 0         |

    @IT-87R1S3
    Scenario: Reject a twelfth included validation without silently charging
      Given an IT-87 entitlement has eleven completed paid validations
      When another validation is requested under that entitlement
      Then the included execution is denied as exhausted
      And no additional credit is silently debited
      And the customer can explicitly authorize a new paid entitlement
      And the exhausted entitlement and its history remain unchanged

    @IT-87R1S4
    Scenario: Use remaining allowance with no available account credits
      Given the account has zero available credits
      And its IT-87 entitlement has remaining included validations
      When an authorized customer submits an eligible revision under that entitlement
      Then the revision can use the remaining allowance without another credit

    @IT-87R1S5
    Scenario: Protect the final included validation from duplicate or concurrent use
      Given an IT-87 entitlement has one included validation remaining
      When concurrent requests and duplicate completion events are received
      Then at most one new distinct attempt is authorized against that remaining place
      And a retry resolves to its existing attempt
      And completion is counted exactly once
      And usage cannot exceed eleven completed paid validations

  @IT-87R2
  Rule: Passing results do not end or reset the allowance

    @IT-87R2S1
    Scenario: Continue validating a report after it passes
      Given a report passed before exhausting its IT-87 entitlement
      And its passing cycle is closed
      When an authorized customer submits a later revision of that appraisal
      Then an explicitly linked successor cycle can use the remaining entitlement
      And no additional credit is required solely because the earlier report passed
      And the count continues across linked cycles without resetting
      And the earlier passing result and closed-cycle history remain unchanged

    @IT-87R2S2
    Scenario Outline: Support validation at completion or during preparation
      Given the customer submits the appraisal <strategy>
      And its schema-valid XML has unfinished work that violates governed data constraints
      When UAD completes data validation under the entitlement
      Then the customer receives the actual findings identifying unfinished or incorrect work
      And the completed validation counts once against the allowance
      And subsequent revisions can use the remaining allowance
      And UAD does not require a passing result to permit an eligible resubmission

      Examples:
        | strategy                     |
        | at the end of preparation    |
        | during report preparation    |

    @IT-87R2S3
    Scenario: Preserve schema gating and free schema checks
      Given a submitted revision fails the governed schema
      When UAD assesses that revision
      Then its schema findings are retained
      And data validation is recorded as "NOT_RUN_SCHEMA_GATE"
      And no data-constraint evaluator is invoked
      And no data findings or data coverage are fabricated
      And the free schema assessment does not consume paid allowance

    @IT-87R2S4
    Scenario: Preserve protection against undelivered validation
      Given an authorized attempt encounters an operational failure before an actionable result
      When the failure is recorded
      Then the existing IT-68 service-failure credit and allowance protections apply
      And an undelivered validation does not consume a completed-validation place
      And retrying does not cause a duplicate charge

  @IT-87R3
  Rule: Explicit report linkage distinguishes revisions from other appraisals

    @IT-87R3S1
    Scenario: Accept changed XML for the explicitly identified appraisal
      Given a report has an account-owned entitlement with remaining allowance
      And its revised XML concerns the same appraisal and subject property
      When the authorized customer explicitly identifies that entitlement
      Then a changed filename or XML content hash does not by itself prevent resubmission
      And the new submission records its own content hash and validation evidence
      And earlier submissions and results remain unchanged

    @IT-87R3S2
    Scenario: Do not select an entitlement from an address hash alone
      Given two separate appraisals concern the same subject-property address
      And their normalized address hashes match
      When a customer submits an appraisal without explicit entitlement linkage
      Then the address hash alone does not select or authorize an existing allowance
      And account authorization and explicit report-entitlement linkage are required

    @IT-87R3S3
    Scenario: Compare subject-property addresses consistently
      Given the entitlement records its subject address and address-normalization version
      When a revision's subject-property address is checked
      Then both addresses are compared using the same deterministic normalization policy
      And the policy includes available unit, locality, region, postal, and country information
      And an address hash is used as a property consistency check rather than an XML content hash
      And address matching does not confer account permission

    @IT-87R3S4
    Scenario: Resolve a missing or changed subject address without silently transferring allowance
      Given a revision has a missing, changed, or ambiguous subject-property address
      When the service cannot verify continuity with the recorded appraisal
      Then the allowance is not silently reused
      And correction or authorized review is required before included execution
      And any approved address clarification is audited
      And clarification does not reset usage or transfer the entitlement to another appraisal
