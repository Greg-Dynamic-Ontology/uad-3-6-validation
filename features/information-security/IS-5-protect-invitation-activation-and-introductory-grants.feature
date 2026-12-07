@IS-5
Feature: Protect invitation activation and introductory grants
  As a prospective UAD customer
  I want invitation activation bound to my verified identity
  So that another person cannot redeem my invitation or duplicate its grant

  # New security iteration referencing IT-73, IT-74, and ADR-0022.
  # Existing account-membership invitations are not equivalent to
  # introductory customer-onboarding invitations.
  #
  # Open policy:
  # Invitation lifetime, grant lifetime, abuse-control thresholds,
  # and the conversion of the proposed $50 benefit into N credits.
  # Tests must use explicit approved configuration rather than invent
  # production values.
  #
  # An introductory grant is not a captured payment or bank deposit.

  Background:
    Given introductory grants follow the approved onboarding eligibility policy
    And invitation activation requires an authenticated verified email identity
    And invitation codes are protected activation credentials

  @IS-5R1
  Rule: Only the intended verified recipient can activate an invitation

    @IS-5R1S1
    Scenario: Reject activation by another verified identity
      Given an invitation identifies one recipient email address
      When a different verified email identity presents its activation code
      Then activation is denied
      And no account, membership, or introductory credits are created

    @IS-5R1S2
    Scenario: Reject activation before email verification
      Given a recipient knows the activation code
      But the recipient's email identity is not verified
      When activation is requested
      Then activation is denied
      And possession of the code does not replace email verification

    @IS-5R1S3
    Scenario Outline: Reject an unusable invitation
      Given an invitation is <condition>
      When its activation is requested
      Then activation is denied
      And no introductory grant is issued
      And the response does not expose another recipient's identity

      Examples:
        | condition                          |
        | expired                            |
        | revoked                            |
        | unrecognized                       |
        | already activated by another user  |

  @IS-5R2
  Rule: Activation credentials resist disclosure and guessing

    @IS-5R2S1
    Scenario: Generate an unpredictable activation code
      When an authorized administrator issues an invitation
      Then its activation code is generated using a cryptographically secure mechanism
      And it is not derived predictably from the recipient or account identifier
      And persistent verification records do not retain a recoverable plaintext code
      And ordinary logs and audit records exclude the code

    @IS-5R2S2
    Scenario: Apply configured protection against repeated activation guesses
      Given an approved activation-abuse policy is configured
      When activation attempts exceed its permitted conditions
      Then further attempts are restricted according to that policy
      And restricted attempts cannot activate an invitation or issue credits
      And diagnostic evidence does not disclose attempted activation codes
      And public responses do not reveal whether a guessed recipient has an invitation

    @IS-5R2S3
    Scenario: Opening an invitation link does not redeem it
      Given an invitation message contains an onboarding link
      When a browser or email-link scanner opens that link
      Then opening the link does not activate the invitation
      And no account or introductory grant is created
      And activation still requires the intended verified identity

  @IS-5R3
  Rule: Introductory grant eligibility survives retries and competing requests

    @IS-5R3S1
    Scenario: Apply concurrent activation requests once
      Given an eligible recipient has a valid invitation
      When concurrent requests attempt to activate it
      Then at most one onboarding activation is committed
      And exactly one approved introductory grant is committed on success
      And retries return the existing outcome without another grant

    @IS-5R3S2
    Scenario: Enforce prior-grant eligibility across onboarding paths
      Given an identity has already received its introductory grant
      When it attempts another grant through signup or another invitation
      Then the prior grant is recognized under the approved eligibility policy
      And no duplicate introductory grant is issued
      And the existing customer account remains available

    @IS-5R3S3
    Scenario: Recover interrupted activation without partial entitlement
      Given invitation activation is in progress
      When the operation fails before its transaction completes
      Then no partial account activation or introductory grant is committed
      And a permitted retry can complete activation safely
      And successful activation retains invitation and grant provenance