@IT-84F2
Feature: Detect conflicting credit quantities during synchronization
  As an authorized operator
  I want synchronization to verify the complete set of quantities for each credit event
  So that conflicting evidence cannot be reported as synchronized

  # Refines IT-84R2S1 through IT-84R2S3 under ADR-0027.
  Background:
    Given SQLite records a committed debit of 1 credit against a 500-credit purchase
    And the available balance is 499 credits
    And I am authorized to recover provenance for this account

  @IT-84F2R1
  Rule: Synchronization succeeds only when the credit evidence agrees with SQLite

    @IT-84F2R1S1
    Scenario: Reject an additional conflicting quantity on the same event
      Given the RDF debit has both the correct quantity of 1 and an additional quantity of 9
      When synchronization retries the debit
      Then the result identifies the financial operation as committed
      And the result reports conflicting evidence for the debit
      And the debit is not counted as synchronized in recovery progress
      And both quantities remain available for authorized investigation
      And the SQLite ledger and balance are unchanged

    @IT-84F2R1S2
    Scenario: Adding the expected quantity cannot conceal a wrong quantity
      Given the RDF debit has only the incorrect quantity of 9
      When synchronization retries the debit twice
      Then neither attempt reports the debit as synchronized
      And the incorrect quantity is not silently removed
      And no additional debit or credit is posted

    @IT-84F2R1S3
    Scenario: Recover a missing quantity without introducing a conflict
      Given the RDF debit is complete except for its missing credit quantity
      When synchronization retries the debit twice
      Then the debit has exactly one credit quantity of 1
      And the debit is reported as synchronized
      And the SQLite balance remains 499 credits

    @IT-84F2R1S4
    Scenario: Distinguish conflicting evidence from an unavailable graph
      Given the RDF destination is unavailable during verification
      When synchronization retries the debit
      Then the result reports pending verification
      And it does not claim a confirmed conflict or successful synchronization
