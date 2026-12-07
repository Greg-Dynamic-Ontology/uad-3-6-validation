@IT-82
Feature: Connect payment processing and merchant payouts
  As the UAD business operator
  I want real customer payments connected to merchant settlement
  So that purchased credits are funded and proceeds reach the business bank account

  # References:
  # IT-78: governed purchases and verified captured payment.
  # ADR-0023: payment processor and business bank architecture.
  # IS-2, IS-3, and IS-4: authorization, provider trust, and secrets.
  #
  # Historical files remain unchanged.
  #
  # Open decisions:
  # Processor selection, merchant account, designated bank account,
  # commercial fees, payout schedule, and reconciliation ownership.
  # Stripe remains a candidate rather than an established selection.
  #
  # Provider configuration may be performed through provider facilities.
  # A custom UAD bank-management interface is not required by this feature.
  # Tests and operational checks must identify their environment.
  # Live charges require a separately authorized verification procedure.

  Background:
    Given a payment processor has been explicitly selected
    And its integration contract and merchant configuration are approved
    And test and production environments are separately identified

  @IT-82R1
  Rule: Real checkout uses the selected provider

    @IT-82R1S1
    Scenario: Create hosted checkout through the configured integration
      Given an authorized account has accepted a package quote
      When UAD starts checkout through the selected provider
      Then the provider receives the recorded purchase terms
      And the checkout identifies the correct merchant environment
      And the returned destination satisfies IS-2
      And no credits are issued before verified capture

    @IT-82R1S2
    Scenario: Apply real provider capture evidence
      Given a provider checkout identifies a recorded purchase
      When authenticated provider evidence confirms matching captured payment
      Then verification follows IS-3
      And IT-78 issues the full quoted credit quantity once
      And the purchase retains the provider payment reference

    @IT-82R1S3
    Scenario: Reconcile a purchase after notification interruption
      Given a provider payment outcome was not applied through notification
      When an authorized reconciliation process queries the provider
      Then it determines the outcome through the trusted integration
      And matching capture can complete the existing purchase
      And reconciliation does not initiate another customer charge

    @IT-82R1S4
    Scenario: Report missing or invalid provider configuration
      Given required provider configuration is missing or inconsistent
      When checkout or verification is requested
      Then UAD reports the affected capability as unavailable
      And it does not substitute a simulated production outcome
      And diagnostics comply with IS-4

  @IT-82R2
  Rule: Merchant settlement is separate from customer credit issuance

    @IT-82R2S1
    Scenario: Preserve full entitlement despite processing fees
      Given a captured payment matches an accepted package quote
      When the provider records a processing fee
      Then the customer's issued credit quantity remains the quoted quantity
      And the fee is distinguishable from the customer entitlement
      And merchant net proceeds can differ from the gross purchase amount

    @IT-82R2S2
    Scenario: Record the approved business payout arrangement
      Given an authorized operator configures the merchant account
      When the provider confirms the designated business bank connection
      Then operational evidence identifies the merchant and payout arrangement
      And sensitive banking credentials are excluded from ordinary logs
      And bank configuration is not represented as a completed payout

    @IT-82R2S3
    Scenario: Reconcile an aggregated merchant payout
      Given a provider payout groups payments and financial adjustments
      When the payout is reconciled
      Then the evidence identifies its provider payout reference
      And it accounts for the applicable payments, fees, refunds, and adjustments
      And it does not assume one purchase equals one bank deposit
      And discrepancies remain visible for investigation

    @IT-82R2S4
    Scenario: Distinguish payout failure from captured customer payment
      Given a customer payment was captured and credits were issued
      When the provider delays or fails the merchant payout
      Then the payout problem is recorded separately
      And it does not create a duplicate customer charge
      And it does not automatically revoke customer credits
      And the payout remains available for reconciliation

  @IT-82R3
  Rule: Readiness claims match the verification evidence

    @IT-82R3S1
    Scenario: Report test-environment verification honestly
      Given checkout and payment verification passed in the provider's test environment
      When readiness evidence is recorded
      Then it identifies the test environment and exercised behaviors
      And it does not claim production capture or bank receipt

    @IT-82R3S2
    Scenario: Verify production readiness under an approved procedure
      Given an authorized production verification procedure has been approved
      When that procedure is executed
      Then evidence records the actual checkout, capture, credit, and payout outcomes
      And any pending or unsuccessful stage remains explicitly identified
      And readiness is not inferred solely from a browser success page