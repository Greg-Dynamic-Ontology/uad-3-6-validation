@IT-81
Feature: Recover validation after insufficient credits
  As a customer submitting a report
  I want to purchase credits and explicitly resume a pending submission
  So that I do not lose my report or pay twice

  # References:
  # IT-66: account-authorized validation cycles.
  # IT-77: exact-content schema gate.
  # IT-78: purchases and verified credit issuance.
  # ADR-0022: pending-submission recovery.
  # IS-6: pending XML protection, integrity, and retention.
  #
  # Historical files remain unchanged.
  #
  # This feature proposes explicit customer resumption.
  # Its acceptance establishes that choice for this iteration.
  #
  # Open decisions:
  # Pending XML retention, deletion, backup treatment, and storage limits.
  # Production retention requires an approved configured policy.
  # This feature does not change which validation operations are chargeable.

  Background:
    Given the caller meets the account's submission prerequisites
    And a new paid validation requires an available credit
    And pending submission retention follows IS-6

  @IT-81R1
  Rule: Insufficient credits produce a recoverable submission outcome

    @IT-81R1S1
    Scenario: Retain a permitted pending submission
      Given the account has insufficient credits for a new paid validation
      And approved pending-submission retention is enabled
      When the customer submits an eligible report
      Then the report is retained as pending under the customer account
      And its content hash and retention deadline are recorded
      And the customer is told that paid execution has not started
      And no validation credit is consumed

    @IT-81R1S2
    Scenario: Explain when pending retention is unavailable
      Given insufficient credits prevent a new paid validation
      And the report cannot be retained under the configured policy
      When the customer submits the report
      Then UAD explains that the report has not been saved for resumption
      And the customer is told how to purchase credits and submit again
      And no validation credit is consumed

    @IT-81R1S3
    Scenario: Retry the same pending submission
      Given a request has already retained a pending report
      When the same account retries that request with the same content
      Then the existing pending submission is returned
      And no duplicate pending submission or debit is created
      And reuse of the request identity with different content is rejected

  @IT-81R2
  Rule: Purchasing credits preserves the pending submission

    @IT-81R2S1
    Scenario: Continue from a pending submission to a purchase
      Given a customer has a retained pending submission
      And the customer has account billing permission
      When the customer chooses to purchase credits
      Then the purchase follows IT-78
      And the pending submission remains associated with its account
      And XML content is not sent to the payment provider

    @IT-81R2S2
    Scenario: Explain recovery when the submitter cannot purchase credits
      Given a customer has a pending submission
      But the customer lacks account billing permission
      When the customer requests credit recovery
      Then UAD explains that an authorized billing user must purchase credits
      And it does not grant billing permission to the submitter
      And the pending submission remains subject to its retention policy

    @IT-81R2S3
    Scenario: Preserve pending state after unsuccessful payment
      Given a customer attempted to purchase credits for a pending submission
      When payment is canceled, declined, or remains unverified
      Then paid validation does not begin
      And the pending submission remains available until its retention limit
      And the customer can retry purchasing without duplicating the submission

  @IT-81R3
  Rule: Only explicit authorized resumption starts execution

    @IT-81R3S1
    Scenario: Offer resumption after credits become available
      Given a retained submission is awaiting credits
      When verified purchase or another approved credit event makes credits available
      Then UAD presents the submission as eligible for resumption
      And it does not automatically start paid validation
      And it does not consume a credit merely because payment completed

    @IT-81R3S2
    Scenario: Resume the exact pending report
      Given the customer explicitly requests resumption
      And current authorization, retention, integrity, and credit checks pass
      When UAD accepts the resumed submission
      Then the execution identifies the retained content hash
      And schema assessment follows IT-77 for that content
      And credit consumption follows the governing validation-cycle rules
      And the resulting run is linked to the pending submission

    @IT-81R3S3
    Scenario: Prevent duplicate resumption effects
      Given a pending submission is being resumed
      When duplicate or concurrent resumption requests arrive
      Then one accepted execution is identified for that resumption
      And no duplicate credit consumption occurs
      And retries return the recorded outcome

    @IT-81R3S4
    Scenario: Recheck credits when resumption is requested
      Given credits were available when the pending page was displayed
      But those credits are no longer available
      When the customer requests resumption
      Then no new paid execution starts
      And no negative balance is created
      And the submission remains pending within its retention limit

    @IT-81R3S5
    Scenario: Explain an expired pending submission
      Given a pending submission is no longer retained
      When the customer requests resumption
      Then UAD explains that a new upload is required
      And it does not execute missing or substituted content
      And it does not consume a validation credit