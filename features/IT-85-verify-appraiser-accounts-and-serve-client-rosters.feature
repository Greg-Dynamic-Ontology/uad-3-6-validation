@IT-85
Feature: Verify appraiser accounts and serve client rosters
  As a licensed appraiser, or a lender or AMC that orders appraisals
  I want appraiser accounts verified by license and linked to the clients they work for
  So that validation stays at the appraiser level while each client sees and pays for its own reports


  # References:
  # IT-79: commercial customer onboarding (signup and invitation).
  # IT-80: introductory grants and credit balances.
  # IT-44 and IT-65: customer accounts and authorization.
  # IT-66: validation-cycle credit consumption.
  # IS-5: invitation activation and introductory-grant protection.
  # ADR-0022: commercialization scope.
  # ADR-0024: protected configuration and hosting.
  # ADR-0025: appraiser-level accounts and many-to-many client rosters.
  #
  # The MVP customer is the individual licensed appraiser.
  # Lenders and AMCs ("clients") are a later phase and receive reports;
  # they do not replace the appraiser's own account.
  #
  # Open decisions:
  # How UAD reads the ASC National Registry (no official API was found;
  # a public data download exists) and how often that data is refreshed.
  # Whether an appraiser must accept before joining a client roster.
  # Which roster details an appraiser may see about the client.
  # The approved introductory credit quantity (IT-80 and IS-5).
  # Treatment of appraisers licensed in more than one state.
  #
  # Introductory-grant protection is specified in IS-5 and IT-80 and is
  # referenced here, not repeated.

  Background:
    Given customer authentication is provided through WorkOS
    And appraiser licenses are checked against the ASC National Registry
    And clients and appraisers are separate customer accounts

  @IT-85R1
  Rule: An appraiser account is verified against the national registry

    @IT-85R1S1
    Scenario: Verify an appraiser at signup
      Given a signed-in person begins appraiser signup
      When the person supplies a license number and issuing state
      And the registry shows an active license for that number and state
      And the registry name matches the person's account name
      Then the appraiser account is marked verified
      And the verified license number, state, and verification date are recorded
      And the registry record used for verification is traceable

    @IT-85R1S2
    Scenario Outline: Refuse verification when the license does not match
      Given a signed-in person begins appraiser signup
      When the supplied license <problem>
      Then the appraiser account is not marked verified
      And no introductory grant is issued
      And the person is told how to correct the information
      And the response does not reveal another appraiser's registry details

      Examples:
        | problem                                      |
        | is not found in the registry                 |
        | is not active                                |
        | belongs to a different name                  |
        | was issued by a different state              |

    @IT-85R1S3
    Scenario: Keep signup recoverable when the registry cannot be checked
      Given a signed-in person has supplied a license number and state
      When the registry check cannot be completed
      Then verification is recorded as pending
      And no introductory grant is issued
      And verification can be retried without repeating signup

    @IT-85R1S4
    Scenario: Refuse a license already verified by another account
      Given a license number and state are verified for one appraiser account
      When a different account supplies the same license number and state
      Then the second account is not marked verified
      And the existing account's verification is unchanged

  @IT-85R2
  Rule: The introductory grant is tied to one verified license

    @IT-85R2S1
    Scenario: Issue the introductory grant once per verified license
      Given an appraiser account has just been verified
      And no introductory grant has been issued for that license number and state
      When onboarding completes
      Then the introductory grant follows IT-80 and IS-5
      And the grant records the verified license it was issued for
      And no later account can receive another introductory grant for that license

  @IT-85R3
  Rule: A client keeps a roster of the appraisers it works with

    @IT-85R3S1
    Scenario: Add a verified appraiser to a client roster
      Given a client account and a verified appraiser account
      When an authorized client administrator adds the appraiser by license number and state
      Then a roster membership links that client and that appraiser
      And the membership records its status and effective date
      And the appraiser's own account and credits are unchanged

    @IT-85R3S2
    Scenario: Let one appraiser belong to several client rosters
      Given an appraiser is on one client's roster
      When a second client adds the same appraiser
      Then the appraiser has an active membership with each client
      And each client sees only its own membership

    @IT-85R3S3
    Scenario: Refuse a duplicate active roster membership
      Given an appraiser has an active membership on a client's roster
      When the same client adds the same appraiser again
      Then no second active membership is created
      And the existing membership is returned unchanged

    @IT-85R3S4
    Scenario: End a roster membership without losing history
      Given an appraiser has an active membership on a client's roster
      When an authorized client administrator ends that membership
      Then the membership records its end date and inactive status
      And reports already produced under it remain linked to it
      And new validations can no longer be run under it

  @IT-85R4
  Rule: Each validation names the client it was run for

    @IT-85R4S1
    Scenario: Run a validation for a client
      Given an appraiser has an active membership on a client's roster
      When the appraiser submits a report for validation for that client
      Then the validation records that roster membership
      And the validation remains the appraiser's work

    @IT-85R4S2
    Scenario: Run a validation for no client
      Given a verified appraiser
      When the appraiser submits a report for validation without choosing a client
      Then the validation records no roster membership
      And no client can see it

    @IT-85R4S3
    Scenario: Show a client only the reports run for it
      Given an appraiser has run validations for two different clients and for no client
      When an authorized user of one client views its reports
      Then that client sees only the validations recorded under its own roster memberships
      And it sees none of the appraiser's other validations

  @IT-85R5
  Rule: The account that ordered the validation pays for it

    @IT-85R5S1
    Scenario Outline: Consume credits from the ordering account
      Given an appraiser runs a validation <ordered>
      When the validation consumes a credit
      Then the credit is taken from <paying account>
      And the consumption record names the roster membership, if any

      Examples:
        | ordered                       | paying account                  |
        | for a client that ordered it  | the client account              |
        | for no client                 | the appraiser's own account     |

    @IT-85R5S2
    Scenario: Refuse a client-ordered validation when the client lacks credits
      Given a client account has no available credits
      When an appraiser runs a validation for that client
      Then the validation is not charged to the appraiser's own account
      And the appraiser is told the client must add credits
      And recovery follows IT-81
