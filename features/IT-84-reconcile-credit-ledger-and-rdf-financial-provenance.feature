@IT-84
Feature: Reconcile the credit ledger and RDF financial provenance
  As an authorized UAD operator
  I want financial state and its RDF provenance consistently linked
  So that account balances and financial relationships can be explained and audited

  # References:
  # IT-78: purchases and captured-payment credit issuance.
  # IT-80: grants and credit balances.
  # IT-82: provider settlement and payouts.
  # IT-83 and IT-69: refunds, disputes, and history.
  # ADR-0023: intended GraphDB financial provenance.
  # IS-7: financial evidence integrity.
  #
  # Historical files remain unchanged.
  #
  # Current payment and cycle implementations use durable SQLite records.
  # This feature does not silently migrate or replace that storage.
  #
  # Required architecture decision before implementation:
  # Identify the authoritative financial store, GraphDB's responsibility,
  # synchronization mechanism, and behavior during GraphDB unavailability.
  # A projection must never become a second independent source of credit issuance.
  #
  # New persistent relationship and reconciliation artifacts use RDF.
  # This does not authorize rewriting historical serialized records.

  Background:
    Given the authoritative financial-storage architecture is explicitly approved
    And financial events have stable identities
    And RDF provenance uses stable identifiers linked to those events
    And access follows IS-7

  @IT-84R1
  Rule: Financial relationships are represented without changing their meaning

    @IT-84R1S1
    Scenario: Represent a purchased-credit issuance in RDF
      Given a committed purchase issued validation credits
      When its RDF provenance is recorded
      Then the graph links the account, purchase, accepted quote, and catalog version
      And it links the provider payment and credit issuance
      And it distinguishes money amounts from validation-credit quantities
      And it retains the authoritative event identity
      And it excludes payment secrets and raw card credentials

    @IT-84R1S2
    Scenario: Represent a complimentary grant in RDF
      Given an approved complimentary grant was committed
      When its provenance is recorded
      Then the graph links the offer, onboarding event, account, and credit grant
      And it does not describe the grant as captured payment or merchant revenue
      And it retains the authoritative grant identity

    @IT-84R1S3
    Scenario: Represent consumption and subsequent adjustments
      Given a credit was consumed, held, refunded, restored, or removed
      When the event's provenance is recorded
      Then the graph identifies the affected credit origin and account
      And it identifies the governing operation and resulting state change
      And corrective events remain linked to original events
      And historical evidence is not silently replaced

    @IT-84R1S4
    Scenario: Represent aggregated payout relationships
      Given a reconciled provider payout groups financial events
      When its RDF provenance is recorded
      Then the graph links the payout to its reconciliation evidence
      And it distinguishes gross payments, fees, refunds, and other adjustments
      And it does not assert a one-purchase-to-one-deposit relationship

  @IT-84R2
  Rule: Synchronization is recoverable and does not repeat financial effects

    @IT-84R2S1
    Scenario: Apply the same provenance event repeatedly
      Given an event's RDF representation already exists
      When synchronization retries that event
      Then the graph retains one logical representation of the event
      And no additional credit issuance or consumption occurs
      And the authoritative financial state is not changed by replaying provenance

    @IT-84R2S2
    Scenario: Handle GraphDB unavailability under the approved architecture
      Given GraphDB is unavailable during a financial operation
      When the operation reaches its provenance step
      Then the approved authoritative-storage and availability policy is enforced
      And the result accurately identifies whether the financial operation committed
      And unrecorded provenance is not reported as synchronized
      And recovery does not repeat a committed financial effect

    @IT-84R2S3
    Scenario: Recover interrupted synchronization
      Given authoritative events exist whose provenance is incomplete
      When synchronization resumes
      Then missing provenance can be reconstructed from those events
      And stable event identities prevent duplicate graph events
      And recovery progress is available to an authorized operator

  @IT-84R3
  Rule: Reconciliation exposes disagreement instead of concealing it

    @IT-84R3S1
    Scenario: Reconcile the balance and its provenance
      Given an account has committed financial events
      When reconciliation compares authoritative state and RDF provenance
      Then it checks event identities and credit quantities
      And it checks the resulting available balance
      And it reports missing, duplicate, or conflicting evidence
      And reconciliation does not itself invent balancing transactions

    @IT-84R3S2
    Scenario: Correct a provenance discrepancy with traceability
      Given reconciliation identifies an incorrect or missing graph relationship
      When an authorized correction is applied under the approved architecture
      Then the correction identifies the discrepancy and its evidence
      And original financial records remain preserved
      And the corrected representation refers to the authoritative event
      And the correction does not create a new customer entitlement

    @IT-84R3S3
    Scenario: Inspect an account's financial relationships
      When an authorized user requests the permitted financial provenance view
      Then the user can follow purchases and grants through their credit effects
      And unresolved reconciliation conditions are visible
      And another account's protected financial information is not disclosed
      And the view identifies the freshness of its synchronized evidence