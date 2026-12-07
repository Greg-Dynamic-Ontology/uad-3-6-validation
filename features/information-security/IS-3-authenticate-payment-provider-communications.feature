@IS-3
Feature: Authenticate payment-provider communications
  As a customer-account owner
  I want payment evidence authenticated and bound to its purchase
  So that forged or repeated messages cannot create financial entitlements

  # New security iteration referencing IT-67, IT-78, and ADR-0023.
  # Provider selection remains a separate decision.
  # Signature format, key management, and freshness checks must follow
  # the selected provider's approved integration contract.
  # No arbitrary replay-window duration is established here.
  # Legitimate retries must remain safe and supported.

  Background:
    Given a payment-provider integration is explicitly configured
    And UAD distinguishes test and production merchant environments
    And purchased credits require independently verified captured payment

  @IS-3R1
  Rule: Untrusted notification content cannot authorize financial changes

    @IS-3R1S1
    Scenario Outline: Reject unverifiable notification authenticity
      Given a payment notification has <condition>
      When UAD assesses the notification
      Then the notification does not authorize a financial state change
      And no validation credits are issued
      And rejection evidence excludes credentials and signing secrets

      Examples:
        | condition                                      |
        | missing required authentication evidence        |
        | invalid authentication evidence                 |
        | content altered after authentication was created |
        | authentication evidence for a different endpoint |

    @IS-3R1S2
    Scenario: Keep a browser return separate from provider verification
      Given the browser presents a successful-checkout claim
      But UAD has no independently verified captured payment
      When UAD handles the browser return
      Then the claim does not authorize credit issuance
      And UAD obtains payment evidence through the trusted provider integration

    @IS-3R1S3
    Scenario: Stop financial changes when verification is unavailable
      Given notification authentication or independent payment verification cannot complete
      When UAD processes a payment notification
      Then it does not infer successful verification
      And it preserves a recoverable unresolved outcome
      And it does not issue credits from the unverified claim

  @IS-3R2
  Rule: Verified payment evidence must match the recorded purchase

    @IS-3R2S1
    Scenario Outline: Prevent issuance from mismatched payment evidence
      Given a recorded purchase awaits captured payment
      When verified payment evidence conflicts with its <attribute>
      Then no credits are issued from that evidence
      And the discrepancy is recorded for reconciliation
      And the original accepted purchase terms remain unchanged

      Examples:
        | attribute                    |
        | purchase identity            |
        | amount                       |
        | currency                     |
        | merchant account             |
        | test or production environment |

    @IS-3R2S2
    Scenario: Prevent a captured payment from funding different purchases
      Given a provider payment has already funded a recorded purchase
      When another purchase attempts to claim that payment
      Then the service does not issue a second entitlement
      And the original payment-to-purchase relationship remains traceable

  @IS-3R3
  Rule: Replay protection preserves safe legitimate retries

    @IS-3R3S1
    Scenario: Apply duplicate authenticated capture messages once
      Given captured payment has already issued its credits
      When authenticated duplicate messages arrive sequentially or concurrently
      Then there remains exactly one issuance for that payment
      And different notification identifiers do not bypass duplicate protection
      And the account balance is not increased again

    @IS-3R3S2
    Scenario: Reject invalid freshness evidence without losing recovery
      Given the selected provider contract requires freshness validation
      When a notification fails that validation
      Then that notification does not authorize a financial change
      And trusted reconciliation can still determine the actual payment outcome

    @IS-3R3S3
    Scenario: Preserve confirmed capture against an older pending event
      Given captured payment and its credit issuance are committed
      When an older authenticated pending event arrives
      Then the event does not undo confirmed capture or repeat issuance
      And refunds and reversals require their own verified financial events