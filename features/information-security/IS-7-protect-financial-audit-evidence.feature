@IS-7
Feature: Protect financial audit evidence
  As a customer-account owner and authorized auditor
  I want financial events attributable and protected against silent alteration
  So that purchases, grants, consumption, and adjustments can be reconciled

  # New security iteration referencing IT-69, IT-78, ADR-0022, and ADR-0023.
  # This does not replace existing financial or refund policy.
  #
  # Current durable payment storage and intended RDF provenance must be
  # reconciled explicitly. This feature does not authorize a storage migration.
  #
  # Open policy:
  # Financial-evidence retention, privileged approval roles, and any
  # required separation of duties.
  # No specific retention period or two-person approval rule is invented here.

  Background:
    Given financial events have stable identities
    And payment records are distinguishable from validation-credit records
    And financial access follows current account and operator permissions

  @IS-7R1
  Rule: Financial changes retain attributable original evidence

    @IS-7R1S1
    Scenario: Record a purchased-credit issuance with its origin
      When verified captured payment issues validation credits
      Then the evidence identifies the customer account
      And it identifies the purchasing actor and accepted quote
      And it identifies the provider payment and merchant environment
      And it identifies the resulting credit issuance
      And it records the event time and outcome
      And it excludes payment credentials and card secrets

    @IS-7R1S2
    Scenario: Distinguish a complimentary grant from purchased credits
      When an approved introductory grant is issued
      Then the evidence identifies its governing offer and authorization
      And it identifies the recipient account and originating onboarding event
      And it records the granted quantity
      And it does not represent the grant as captured customer payment
      And it does not imply a bank deposit

    @IS-7R1S3
    Scenario: Correct financial state without erasing original events
      Given a committed financial event requires correction
      When an authorized correction is approved under the governing policy
      Then a linked compensating or corrective event is recorded
      And the original financial event remains available
      And the correction identifies its actor, reason, time, and affected records
      And the correction cannot silently rewrite the original purchase terms

  @IS-7R2
  Rule: Privileged financial operations require explicit authorization

    @IS-7R2S1
    Scenario: Reject an unauthorized credit adjustment
      Given a user lacks permission to perform a financial adjustment
      When the user attempts to grant, remove, hold, or restore credits
      Then the operation is denied
      And the financial balance remains unchanged
      And safe evidence of the denied operation is recorded

    @IS-7R2S2
    Scenario: Prevent development credit provisioning in production
      Given UAD is operating in a production environment
      When a development test-credit provisioning mechanism is invoked
      Then the mechanism refuses to provision credits
      And no synthetic payment or development grant enters the production ledger
      And the refusal does not expose production credentials

    @IS-7R2S3
    Scenario: Restrict financial evidence to its authorized audience
      Given financial evidence belongs to a customer account
      When a user requests its history, receipt, or audit export
      Then current authorization for that account and operation is checked
      And unauthorized access is denied
      And the export excludes credentials and unnecessary sensitive information

  @IS-7R3
  Rule: Duplicate events and storage failures cannot silently corrupt the ledger

    @IS-7R3S1
    Scenario: Preserve one financial effect across retries
      Given a financial operation has a stable committed identity
      When the operation is retried or its provider event is delivered again
      Then the committed effect is not applied twice
      And retry evidence remains linked to the original operation

    @IS-7R3S2
    Scenario: Prevent unrecorded credit changes
      Given a credit change requires durable financial evidence
      When that evidence cannot be committed
      Then the operation does not expose the credit change as completed
      And recovery can determine whether the operation committed
      And a retry does not duplicate the financial effect

    @IS-7R3S3
    Scenario: Detect disagreement between financial records and provenance
      Given financial state and its provenance are represented in separate stores or projections
      When reconciliation detects a disagreement
      Then the disagreement is recorded and surfaced to an authorized operator
      And the system does not silently report the records as reconciled
      And correction follows the declared authoritative-storage policy
      And original evidence is preserved

    @IS-7R3S4
    Scenario: Detect unauthorized alteration of financial evidence
      Given committed financial evidence is subject to approved integrity controls
      When an unauthorized alteration is detected
      Then the integrity failure is surfaced to an authorized operator
      And affected evidence is not represented as verified
      And investigation preserves the available original and alteration evidence