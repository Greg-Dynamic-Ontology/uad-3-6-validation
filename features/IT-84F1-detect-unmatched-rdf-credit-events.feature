@IT-84F1
Feature: Detect RDF credit events without an authoritative ledger event
  As an authorized operator
  I want reconciliation to check RDF events against SQLite in both directions
  So that unexplained credit activity cannot appear current

  # Refines IT-84R3S1 and IT-84R3S3 under ADR-0027.
  Background:
    Given I am authorized to inspect account A
    And SQLite records an issuance of 500 credits and one debit of 1 credit for account A
    And the RDF graph contains matching evidence for both events

  @IT-84F1R1
  Rule: Every credit event attributed to the account must match its ledger history

    @IT-84F1R1S1
    Scenario: Detect an extra debit with an unknown event identity
      Given RDF contains a second debit for account A with a distinct subject and an unknown ledger event ID
      When I reconcile account A
      Then the report identifies the extra debit as unmatched evidence
      And the financial view does not report current evidence
      And SQLite still shows 499 available credits
      And reconciliation changes neither SQLite nor RDF

    @IT-84F1R1S2
    Scenario: Detect offsetting events even when the totals agree
      Given RDF contains an unmatched grant of 2 credits and an unmatched debit of 2 credits for account A
      When I reconcile account A
      Then the report identifies both unmatched events despite the matching balance

    @IT-84F1R1S3
    Scenario: Detect a credit event without a ledger event ID
      Given an additional RDF credit change belongs to account A but has no ledger event ID
      When I reconcile account A
      Then the report identifies the affected RDF subject and the missing identity
      And no ledger event is created

    @IT-84F1R1S4
    Scenario: Respect account boundaries in a shared graph
      Given an unrelated RDF credit event belongs exclusively to account B
      When I reconcile account A
      Then the evidence for account A is current
      And the report contains no event or protected information from account B
