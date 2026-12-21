@IT-84F3
Feature: Verify purchase identities and relationships during reconciliation
  As an authorized operator
  I want to trace each purchased issuance to the purchase recorded in SQLite
  So that a correct credit balance cannot conceal an incorrect financial relationship

  # Refines IT-84R1S1, IT-84R3S1 and IT-84R3S3 under ADR-0027.
  Background:
    Given I am authorized to inspect account A
    And SQLite links a committed issuance to purchase P for account A
    And the RDF graph initially matches that issuance and its purchase evidence

  @IT-84F3R1
  Rule: Validate both the purchase link and the identity of the linked resource

    @IT-84F3R1S1
    Scenario: Detect an incorrect identifier on the expected purchase resource
      Given the RDF purchase ID is changed from P to Q without changing the issuance link
      When I reconcile account A
      Then the report identifies a conflicting purchase ID for the authoritative issuance
      And the financial view does not report current evidence
      And neither the financial records nor the graph are modified

    @IT-84F3R1S2
    Scenario: Detect an ambiguous purchase identity
      Given the linked RDF purchase has both identifiers P and Q
      When I reconcile account A
      Then the report identifies the ambiguous purchase identity even though P is present

    @IT-84F3R1S3
    Scenario: Detect a missing purchase identifier
      Given the issuance still links to the purchase but its RDF purchase ID is absent
      When I reconcile account A
      Then the report identifies missing purchase evidence for that issuance

    @IT-84F3R1S4
    Scenario: Reject a substituted purchase from a different account
      Given the RDF issuance points to a purchase belonging to account B
      When I reconcile account A
      Then the report identifies the incorrect relationship for the issuance in account A
      And no protected details from account B are disclosed

    @IT-84F3R1S5
    Scenario: Accept a complete and unambiguous purchase chain
      When I reconcile account A
      Then no purchase discrepancy is reported
      And the evidence is current
