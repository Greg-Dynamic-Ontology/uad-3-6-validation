@IT-94
Feature: Account for every financial publication outcome
  # Defines recovery coverage for IT-91. IT-84F4 separately governs authorized corrections.
  Background:
    Given an authorized recovery worker and an isolated RDF destination
    And financial authority remains exclusively in SQLite

  @IT-94R1
  Rule: Discover committed work across ledger and merchant records

    @IT-94R1S1
    Scenario: Recover a payout without a customer credit event
      Given a reconciled paid payout combines purchases from two customer accounts
      And the process stopped immediately after the merchant payout commit
      When recovery runs twice with no new credit history
      Then exactly one payout for its environment, merchant and payout ID links both purchases
      And the verified components and net amount match SQLite
      And no provider call or customer balance change occurs
      And neither customer can inspect the other customer's evidence

    @IT-94R1S2
    Scenario: A later failure supersedes published payout evidence
      Given a reconciled paid payout was published
      When a verified failure for the same merchant payout commits and recovery runs
      Then the prior paid evidence remains historical and is not reported as current
      And the failure is visible to an authorized operator after restart
      And no purchase or customer credit is reversed by the payout failure

    @IT-94R1S3
    Scenario: Do not silently omit financial exceptions
      Given a completed refund and payment reversal produced a reconciliation_required record
      And an unrecognized financial event exists beside a valid debit
      When recovery and reconciliation run
      Then the overlap remains traceable to both operations for authorized review
      And the unrecognized event is identified as unsupported
      And neither exception is counted as synchronized or changes available credits
      And the valid debit is processed and the account is not reported fully reconciled

    @IT-94R1S4
    Scenario: Recover from an ambiguous RDF commit
      Given a committed debit has several required RDF statements
      When the destination commits the publication but its acknowledgement is lost
      Then the publication remains unconfirmed until the full evidence is read back
      When recovery verifies the complete evidence after restart
      Then one logical debit is synchronized without a second financial operation
      And any conflicting evidence remains available for investigation

    @IT-94R1S5
    Scenario: Isolate an incomplete publication
      Given publication stops after only the debit identity becomes visible
      When the account is inspected before recovery
      Then the debit is not reported as synchronized and the authoritative balance is unchanged
      When the destination becomes available and recovery runs twice
      Then the complete debit is verified once under the original identity

  @IT-94R2
  Rule: Commit each logical RDF publication atomically after the SQLite commit

    @IT-94R2S1
    Scenario: Never publish from an open financial transaction
      Given a financial write and its durable recovery evidence are awaiting SQLite commit
      When the publisher checks for work through an independent connection
      Then the uncommitted event is invisible and no GraphDB transaction begins for it
      When the SQLite commit fails
      Then neither the financial change nor its publication work survives
      And no RDF evidence for that event exists

    @IT-94R2S2
    Scenario: Roll back a partially written GraphDB transaction
      Given SQLite committed an issuance and durable publication work together
      And the financial write lock has been released
      When the publisher begins one GraphDB transaction for the issuance and its purchase relationships
      And a write fails after the first statement and before commit
      Then the publisher rolls back the GraphDB transaction
      And an independent reader sees the original graph with no partial issuance
      And SQLite retains the issuance and outstanding publication work
      When the same event is retried in one successful GraphDB transaction
      Then an independent reader sees the entire issuance and purchase relationships together
      And only verified complete evidence permits marking the publication synchronized

    @IT-94R2S3
    Scenario: Recover after GraphDB commits before the SQLite acknowledgement
      Given GraphDB committed the entire RDF event and its relationships
      And the publisher terminated before recording success in SQLite
      When a replacement publisher discovers the original work after restart
      Then it verifies the committed RDF against the original SQLite identity and facts
      And it records synchronization without a duplicate financial or logical RDF event
