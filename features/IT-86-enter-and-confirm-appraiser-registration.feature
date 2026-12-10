@IT-86
Feature: Enter and confirm appraiser registration
  As a signed-in appraiser
  I want a UAD page where I enter my license details and confirm the registry match
  So that my account is verified as mine before I validate reports

  # References:
  # IT-85: verification rules for appraiser accounts (R1) and the
  #        one-grant-per-license rule (R2). This feature is the page for them;
  #        it does not restate those rules.
  # IT-79: commercial customer onboarding.
  # IT-80 and IS-5: introductory grants and their protection.
  # IS-2: same-origin protection for state-changing requests.
  # ADR-0025: appraiser-level accounts and client rosters.
  #
  # Open decisions:
  # Whether the page asks for the name or uses the signed-in account name.
  # Which registry details are shown for confirmation.
  # How a verified appraiser changes or adds a license (support only, or self-service).
  # Limits on repeated lookups to prevent harvesting registry data (a future IS scenario).
  # Wording of correction guidance and the support contact.

  Background:
    Given customer authentication is provided through WorkOS
    And appraiser licenses are checked against the ASC National Registry under IT-85

  @IT-86R1
  Rule: A signed-in person can enter registration details

    @IT-86R1S1
    Scenario: Show the registration page to an unverified appraiser
      Given a signed-in person whose appraiser account is not verified
      When the person opens the appraiser registration page
      Then the page asks for a license number and the issuing state
      And the state is chosen from the list of licensing jurisdictions
      And the page shows the account name the registry record must match
      And opening the page records nothing and issues no credits

    @IT-86R1S2
    Scenario: Require sign-in before registration
      Given a visitor who is not signed in
      When the visitor opens the appraiser registration page
      Then the visitor is sent to sign in
      And returns to the registration page after signing in
      And no registration details are recorded

    @IT-86R1S3
    Scenario Outline: Check entered details before looking them up
      Given a signed-in person is on the registration page
      When the person submits <entry>
      Then the page explains what to correct
      And the registry is not consulted
      And the entered values remain on the page for correction

      Examples:
        | entry                                   |
        | no license number                       |
        | no issuing state                        |
        | a license number with invalid characters |

    @IT-86R1S4
    Scenario: Keep the license number exactly as entered
      Given a signed-in person enters a license number with leading zeros
      When the details are looked up and later recorded
      Then the license number keeps its leading zeros and characters as entered

  @IT-86R2
  Rule: The appraiser confirms a matching registry record

    @IT-86R2S1
    Scenario: Show a matching registry record for confirmation
      Given a signed-in person submits a license number and state
      And the registry record is active for that state and matches the account name
      When the lookup completes
      Then the page shows the matching record for confirmation
      And the account is not yet verified

    @IT-86R2S2
    Scenario: Confirm the registration
      Given the page is showing a matching registry record
      When the appraiser confirms that the record is theirs
      Then the account is verified under IT-85R1S1
      And any introductory grant follows IT-85R2S1
      And the appraiser sees that registration is complete
      And repeating the confirmation does not verify or grant again

    @IT-86R2S3
    Scenario: Decline a shown record
      Given the page is showing a matching registry record
      When the appraiser says the record is not theirs
      Then the account is not verified
      And the appraiser can enter different details

  @IT-86R3
  Rule: The page explains problems without exposing other appraisers

    @IT-86R3S1
    Scenario: Explain a registry mismatch
      Given a signed-in person submits details that IT-85R1S2 refuses
      When the lookup completes
      Then the page explains how to correct the details or get help
      And it shows no registry details for the entered license

    @IT-86R3S2
    Scenario: Explain that the registry cannot be checked now
      Given a signed-in person submits a license number and state
      When the registry check cannot be completed
      Then the page says verification is pending under IT-85R1S3
      And the appraiser can retry later without entering the details again

    @IT-86R3S3
    Scenario: Explain a license already registered to another account
      Given the entered license is already verified for a different account under IT-85R1S4
      When the lookup completes
      Then the page says the license cannot be registered to this account
      And it offers a way to contact support
      And it does not reveal the other account

  @IT-86R4
  Rule: A verified appraiser can review their registration

    @IT-86R4S1
    Scenario: Show the recorded registration to a verified appraiser
      Given an appraiser account is verified
      When the appraiser opens the registration page
      Then the page shows the verified license number, state, and verification date
      And it does not offer the entry form again
