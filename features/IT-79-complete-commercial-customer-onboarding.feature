@IT-79
Feature: Complete commercial customer onboarding
  As a prospective UAD customer
  I want to establish my customer account through signup or invitation
  So that I can use validation services under my verified identity

  # References:
  # IT-73: invitation onboarding.
  # IT-74: self-service signup.
  # IT-44 and IT-65: customer accounts and authorization.
  # ADR-0022: commercialization scope.
  # IS-5: invitation and introductory-grant protection.
  #
  # This new iteration carries forward the onboarding requirements.
  # Historical feature, test, implementation, and setup files are preserved.
  # Existing matching tests may provide explicitly linked acceptance evidence.
  #
  # Open decisions:
  # Whether signup and invitation retain the same introductory offer.
  # Invitation lifetime and the approved introductory grant quantity.
  # The proposed $50 offer does not itself define a credit quantity.
  #
  # Identity registration, customer-account creation, and introductory
  # credit issuance are distinct operations.

  Background:
    Given customer authentication is provided through WorkOS
    And onboarding uses the existing UAD identity and account model
    And introductory offers use approved configured terms

  @IT-79R1
  Rule: Signup establishes an account under a verified identity

    @IT-79R1S1
    Scenario: Begin signup from the public UAD page
      Given a prospective customer has not completed onboarding
      When the customer selects signup
      Then UAD explains the account-creation process
      And the customer can establish or use an existing sign-in identity
      And viewing signup does not create an account or issue credits

    @IT-79R1S2
    Scenario: Complete self-service signup
      Given the customer has a verified authenticated identity
      And the customer supplied the required account information
      And no pending invitation requires the invitation onboarding path
      When the customer completes signup
      Then a durable UAD user is linked to the authenticated identity
      And a customer account is established under the existing account rules
      And the user becomes an active owner of that account
      And any introductory grant follows IT-80
      And the customer reaches the account landing page

    @IT-79R1S3
    Scenario: Resume signup after authentication
      Given a customer began signup before completing authentication
      When the customer returns with a verified authenticated identity
      Then onboarding resumes without creating a duplicate identity
      And the customer can complete the outstanding account information
      And authentication alone does not issue introductory credits

  @IT-79R2
  Rule: Invitation onboarding reaches the intended recipient

    @IT-79R2S1
    Scenario: Review selected invitation recipients before sending
      Given an authorized administrator has an approved recipient list
      When the administrator selects prospective customers
      Then the selected recipients and offer terms are available for review
      And selection alone sends no invitations
      And selection alone creates no accounts or credits

    @IT-79R2S2
    Scenario: Issue an actionable personalized invitation
      Given an authorized administrator approves a recipient and offer
      When the invitation is issued
      Then the invitation identifies its intended recipient
      And it records an expiration under the approved policy
      And the recipient receives onboarding instructions and an activation code
      And the message explains the offered validation-credit quantity
      And issuing the invitation does not create an account or grant credits
      And activation-code handling follows IS-5

    @IT-79R2S3
    Scenario: Recover invitation delivery without duplicating onboarding
      Given an invitation has been recorded
      And delivery failed or its outcome is uncertain
      When an authorized operator retries delivery
      Then delivery remains linked to the recorded invitation
      And retrying delivery does not create an additional grant entitlement
      And the recorded delivery outcome does not claim unverified receipt

      @IT-79R2S4
    Scenario: Activate an invitation under the intended verified identity
      Given the intended recipient is authenticated with a verified identity
      And the invitation is valid and unactivated
      When the recipient supplies the matching activation code
      Then the invitation is activated under IS-5
      And the customer account and owner membership are established
      And any introductory grant follows IT-80
      And the customer reaches the account landing page

  @IT-79R3
  Rule: Onboarding survives retries and interruptions

    @IT-79R3S1
    Scenario: Retry completed onboarding
      Given a customer has completed signup or invitation activation
      When the same completion request is retried
      Then the existing onboarding outcome is returned
      And no duplicate account or membership is created
      And no additional introductory grant is issued

    @IT-79R3S2
    Scenario: Recover interrupted onboarding
      Given onboarding has started
      When an operation fails before completion
      Then partial work is not presented as completed onboarding
      And recovery can identify and safely complete or roll back that work
      And retries do not duplicate accounts, memberships, or grants

    @IT-79R3S3
    Scenario: Preserve completed onboarding across restart
      Given onboarding has completed
      When the application restarts and the customer signs in again
      Then the identity link and account membership remain available
      And the customer is not asked to repeat completed activation
      And the remaining credit balance is preserved