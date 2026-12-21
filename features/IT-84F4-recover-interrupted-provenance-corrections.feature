@IT-84F4
Feature: Recover interrupted provenance corrections with complete audit evidence
  As an authorized operator
  I want a corrected relationship and its audit evidence to remain consistent
  So that every completed correction can be explained after a failure or restart

  # Refines IT-84R3S2 and IT-84R3S3 under ADR-0027 and IS-7.
  # Either atomic rollback or durable recovery may satisfy the interruption cases.
  Background:
    Given the SQLite ledger identifies the correct credit origin for a debit
    And reconciliation found an incorrect RDF credit origin for that debit
    And an authorized operator requested correction of that relationship

  @IT-84F4R1
  Rule: A correction is complete only when the repaired link and audit evidence are verifiable

    @IT-84F4R1S1
    Scenario: Interrupt the write before the original evidence is preserved
      Given the RDF destination fails while recording the previous origin
      When the correction is attempted
      Then the original relationship remains available for investigation
      And the correction is not reported as complete
      And no financial transaction is created

    @IT-84F4R1S2
    Scenario: Interrupt the final audit write after the relationship changes
      Given the destination accepts the corrected link but fails on the final audit write
      When the service restarts and the graph becomes available
      Then the original discrepancy or a recoverable incomplete correction is visible
      And the account view does not report current evidence while the correction is incomplete
      And the original operator, discrepancy and previous value are recoverable if the link changed

    @IT-84F4R1S3
    Scenario: Resume an interrupted correction after restart
      Given a correction was interrupted before its audit record was complete
      When an authorized operator resumes the same correction
      Then the debit has only the authoritative credit origin
      And exactly one completed audit record identifies the correction and authoritative event
      And it records the original operator, timestamp, discrepancy, predicate, previous value and corrected value
      And reconciliation confirms the corrected relationship
      And SQLite financial records and customer entitlements are unchanged

    @IT-84F4R1S4
    Scenario: Retry after completion was recorded but acknowledgement was lost
      Given the corrected link and complete audit record were committed
      But the caller did not receive confirmation
      When an authorized operator retries the same correction
      Then the existing completion is recognized
      And no additional audit record, credit or debit is created

    @IT-84F4R1S5
    Scenario: Prevent unauthorized recovery
      Given a correction is awaiting recovery
      When a user without correction permission attempts to resume it
      Then access is denied without disclosing protected evidence
      And the financial records, relationship and audit evidence remain unchanged
