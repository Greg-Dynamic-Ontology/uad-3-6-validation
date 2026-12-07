@IT-80
Feature: Govern introductory grants and credit balances
  As a customer-account owner
  I want grants, purchases, and consumption represented consistently
  So that my available validation entitlement is clear and correct

  # References:
  # IT-18: customer-owned validation credits.
  # IT-66: validation-cycle credit consumption.
  # IT-73 and IT-74: introductory onboarding grants.
  # IT-78: purchased-credit issuance.
  # ADR-0022 and ADR-0023: commercialization and payment architecture.
  # IS-5 and IS-7: grant protection and financial evidence.
  #
  # Historical files remain unchanged.
  #
  # Open decisions:
  # Conversion of the proposed $50 offer into N validation credits.
  # Eligible signup and invitation offers.
  # Complimentary-credit expiration.
  # Promotional-versus-purchased consumption order.
  # Low-credit warning threshold.
  #
  # No dollar-denominated wallet or new $50 purchase package is introduced.
  # Development test-credit provisioning is not a commercial grant mechanism.

  Background:
    Given validation credits belong to customer accounts
    And purchased credits retain their originating purchase
    And complimentary grants retain their originating offer
    And only available credits can authorize paid validation

  @IT-80R1
  Rule: Introductory grants use explicit approved terms

    @IT-80R1S1
    Scenario: Configure an introductory offer in validation-credit units
      Given an introductory offer has been approved
      When its terms are configured
      Then the offer identifies a positive whole-number credit quantity
      And it identifies eligibility and expiration treatment
      And its terms have a stable version
      And the proposed $50 value is not silently treated as 50 credits

    @IT-80R1S2
    Scenario: Refuse issuance when grant terms are unresolved
      Given an offer lacks approved credit quantity or required eligibility terms
      When introductory grant issuance is requested
      Then no grant is issued
      And the unresolved configuration is reported
      And no default commercial policy is silently substituted

    @IT-80R1S3
    Scenario: Issue a complimentary grant without creating a payment
      Given onboarding establishes eligibility for an approved offer
      When the grant is committed
      Then exactly the approved quantity is credited to the customer account
      And the grant identifies the offer version and onboarding event
      And no provider charge is initiated
      And no captured payment or bank deposit is recorded

  @IT-80R2
  Rule: Eligibility and retry handling prevent duplicate grants

    @IT-80R2S1
    Scenario: Apply an eligible grant once
      Given an eligible onboarding event requests a grant
      When duplicate or concurrent issuance requests arrive
      Then one grant is committed for that entitlement
      And each retry resolves to the existing grant
      And the account balance is increased only once

    @IT-80R2S2
    Scenario: Recognize an earlier introductory grant across onboarding paths
      Given the customer has already received the introductory entitlement
      When signup or another invitation requests the same introductory benefit
      Then the earlier grant is recognized under the approved eligibility policy
      And no duplicate introductory entitlement is issued
      And the existing account remains accessible

  @IT-80R3
  Rule: Balances distinguish available entitlement from other credit states

    @IT-80R3S1
    Scenario: Display an account's current credit balance
      Given an authorized customer opens the account credit view
      When the balance is presented
      Then it reflects committed purchases, grants, and consumption
      And held, expired, or removed credits are not presented as available
      And purchased and complimentary origins remain distinguishable
      And the view does not expose another account's balance

    @IT-80R3S2
    Scenario: Apply the approved consumption order
      Given an account holds purchased and complimentary credits
      And an approved consumption-order policy is configured
      When a paid validation consumes one credit
      Then the selected credit follows that policy
      And the consumption identifies its originating credit lot
      And retry handling does not consume another credit

    @IT-80R3S3
    Scenario: Apply configured complimentary-credit expiration
      Given a complimentary grant has explicit approved expiration treatment
      When that treatment makes credits unavailable
      Then those credits can no longer authorize new paid validation
      And the balance and history explain the change
      And expiration does not fabricate a payment refund

    @IT-80R3S4
    Scenario: Present a configured low-credit warning
      Given an approved low-credit threshold is configured
      When the available balance meets the warning condition
      Then the account view explains that credits are running low
      And it offers the authorized purchase path
      And the warning does not itself initiate payment or consume credits

  @IT-80R4
  Rule: Credit history explains the balance

    @IT-80R4S1
    Scenario: Trace balance changes to their originating events
      When an authorized customer reviews credit history
      Then each grant, purchase, consumption, and adjustment has a stable identity
      And each entry identifies its quantity and originating event
      And corrections preserve original evidence under IS-7
      And the recorded changes reconcile to the displayed balance