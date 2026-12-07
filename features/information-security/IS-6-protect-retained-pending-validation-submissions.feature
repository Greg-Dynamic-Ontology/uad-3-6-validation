@IS-6
Feature: Protect retained pending validation submissions
  As a customer awaiting sufficient validation credits
  I want my pending XML protected and its identity preserved
  So that purchasing credits does not expose or substitute my report

  # New security iteration referencing ADR-0022, IT-66, and IT-77.
  # This governs pending submissions retained before paid execution.
  # It does not change historical validation-cycle or credit requirements.
  #
  # Open policy:
  # Pending-submission retention duration, deletion timing, backup treatment,
  # permitted file size, and account storage limits.
  # Production retention must not be enabled without approved policy.
  #
  # Explicit customer resumption is proposed in ADR-0022.
  # Payment success alone does not authorize automatic resumption.

  Background:
    Given pending submissions belong to a specific customer account
    And their retention follows an approved configured policy
    And access requires current account authorization

  @IS-6R1
  Rule: Pending XML is accessible only through authorized account operations

    @IS-6R1S1
    Scenario: Deny another account access to a pending submission
      Given a pending submission belongs to one customer account
      When a user from another account requests its content or resumption
      Then access is denied
      And possession of the submission identifier does not confer authorization
      And the XML content and sensitive metadata are not disclosed

    @IS-6R1S2
    Scenario: Recheck authorization before resumption
      Given a user was authorized when a submission was retained
      And the user's account permission has subsequently been removed
      When the user requests resumption
      Then current authorization is evaluated
      And resumption is denied
      And no validation credit is consumed by that denied request

    @IS-6R1S3
    Scenario: Protect retained XML and its access credentials
      When UAD retains a pending submission
      Then its content is protected in transit and encrypted at rest
      And storage access is restricted to authorized service identities
      And it is not exposed through a public static-file location
      And its content and access credentials are excluded from ordinary logs
      And XML content is not included in payment-provider metadata

  @IS-6R2
  Rule: Resumption validates the intended retained content

    @IS-6R2S1
    Scenario: Verify content integrity before resumption
      Given a pending submission has a recorded content hash and account association
      When an authorized customer explicitly resumes it
      Then the retained content is checked against its recorded hash
      And its account association is verified
      And a mismatch blocks execution and credit consumption
      And the mismatch is recorded without exposing XML content

    @IS-6R2S2
    Scenario: Enforce the schema gate on resumed content
      Given an authorized customer resumes a pending submission
      When UAD prepares it for data validation
      Then schema assessment applies to the exact resumed XML
      And a different submission's schema success cannot authorize data validation
      And IT-77 governs whether data validation may execute

    @IS-6R2S3
    Scenario: Prevent duplicate execution from concurrent resumption
      Given a pending submission is eligible for resumption
      When duplicate or concurrent resumption requests arrive
      Then they resolve to one accepted execution under the request's retry identity
      And they do not consume duplicate credits
      And a conflicting content substitution is rejected

  @IS-6R3
  Rule: Retention and deletion are explicit and enforceable

    @IS-6R3S1
    Scenario: Refuse retention without an approved policy
      Given no approved pending-submission retention policy is configured
      When insufficient credits prevent a submission from proceeding
      Then UAD does not silently retain the XML indefinitely
      And it explains that pending retention is unavailable
      And the customer is not told that the submission has been saved

    @IS-6R3S2
    Scenario: Expire retained content according to policy
      Given a pending submission has reached its configured retention limit
      When retention enforcement runs
      Then the submission becomes unavailable for resumption
      And content deletion follows the approved storage and backup policy
      And retained audit evidence excludes the deleted XML content

    @IS-6R3S3
    Scenario: Bound pending-upload resource consumption
      Given approved upload-size and account-storage limits are configured
      When a pending upload would exceed a limit
      Then the upload is rejected before unbounded storage is consumed
      And the customer receives an actionable explanation
      And existing authorized submissions are not silently overwritten