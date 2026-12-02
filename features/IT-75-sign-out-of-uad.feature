# Extends IT-2R5S4; does not replace its session-termination requirement.
# IT-44 and IT-65 continue to govern accounts and memberships.
# Signing out ends the current UAD/WorkOS session; it does not close an account,
# delete a user, or request sign-out from every device or an upstream provider.
#
# URL contract:
#   POST /logout     starts sign-out through a protected UAD browser action.
#   GET /signed-out  is the public return page after WorkOS sign-out.
# Local WorkOS default Sign-out URI: http://localhost:4000/signed-out
# Deployment uses its configured public HTTPS origin, never the local address.
# The sign-out return page must not automatically initiate sign-in.
#
# Live QA (LQAS):
# Run @LQAS scenarios in a real browser against the running application and
# its configured WorkOS environment. Do not substitute mocked authentication.
# Record expected identity, selected account, environment, visible outcome,
# and session outcome without recording secrets, cookies or callback codes.
# Missing verification email, unavailable server or mismatched WorkOS settings
# is BLOCKED setup evidence, not a successful test or a product-behavior RED.

@IT-75
Feature: Sign out of UAD through a defined browser workflow
  As a signed-in UAD user
  I want to end my current session and see a clear signed-out page
  So that the browser can no longer use that session to access my customer data

  Background:
    Given the UAD application is running at its configured public address
    And sign-in and local-user linkage follow IT-2
    And UAD uses WorkOS to manage the authenticated session

  @IT-75R1
  Rule: Sign-out has a configured public return address

    @IT-75R1S1 @LQAS
    Scenario: Open the signed-out return page without authentication
      When a visitor opens "/signed-out"
      Then UAD returns a public page successfully
      And the page identifies UAD
      And it offers a visible "Sign in" action
      And it offers a visible "Home" action
      And it discloses no previous user's identity or customer-account information
      And it does not automatically start sign-in
      And visiting the page alone does not claim that a session was terminated

    @IT-75R1S2 @LQAS
    Scenario: Configure the WorkOS sign-out destination for the running application
      Given the operator knows the public address of the running UAD application
      When the operator configures the default WorkOS Sign-out URI
      Then the saved address is that public address followed by "/signed-out"
      And for local development the saved address is "http://localhost:4000/signed-out"
      And the setting belongs to the WorkOS environment used by that application
      And the operator can verify the saved address
      And a completed browser sign-out returns to that address

  @IT-75R2
  Rule: Explicit sign-out ends the current authenticated session

    @IT-75R2S1 @LQAS
    Scenario: Sign out from a customer-account page
      Given the user has completed real WorkOS sign-in
      And the browser displays a customer-account page the user may access
      When the user selects the visible "Sign out" action
      Then the browser submits a protected POST request to "/logout"
      And UAD clears its local session and selected-account context
      And the associated WorkOS session is ended
      And the browser returns to the configured "/signed-out" page
      And the page presents a signed-out completion message
      And it offers "Sign in" and "Home" actions
      And account records, memberships, credits, validation work and history remain unchanged

    @IT-75R2S2 @LQAS
    Scenario: Require authentication after signing out
      Given the user has successfully signed out
      When the user returns to a protected customer-account page
      Then UAD requires authentication
      And it returns no protected customer data
      And the former session cannot authorize a protected API operation
      And refreshing a previously opened account page does not restore access

    @IT-75R2S3
    Scenario: Reject an untrusted sign-out request
      Given a user has an authenticated UAD session
      When a sign-out POST fails UAD's cross-site request protection
      Then UAD rejects the request
      And it does not terminate the user's session
      And a GET request to "/logout" does not terminate a session

    @IT-75R2S4
    Scenario: Repeat sign-out without a valid local session
      Given the browser has no valid UAD session
      When the visitor submits a permitted sign-out request
      Then UAD clears any unusable local session cookie
      And the visitor can reach the public signed-out page
      And UAD does not disclose a former user's identity
      And no customer records are changed
      And UAD does not claim to have revoked an unidentified WorkOS session

  @IT-75R3
  Rule: Sign-out failures and destinations are handled honestly

    @IT-75R3S1
    Scenario: Report an unconfirmed WorkOS sign-out
      Given a user requests sign-out
      And UAD has cleared the browser's local session
      When WorkOS session termination cannot be confirmed
      Then UAD does not report complete sign-out as confirmed
      And the browser receives a clear explanation of the incomplete outcome
      And the explanation provides a safe next step
      And protected local operations require authentication
      And diagnostic output contains no authentication secrets

    @IT-75R3S2
    Scenario: Prevent an arbitrary sign-out return destination
      Given a sign-out request supplies an unapproved return address
      When UAD handles the request
      Then UAD does not redirect the browser to that address
      And UAD uses its configured sign-out destination or rejects the invalid request
      And no session credentials are disclosed to the supplied address

    @IT-75R3S3 @LQAS
    Scenario: Sign in again after a completed sign-out
      Given the browser displays the signed-out completion page
      When the user selects "Sign in"
      Then the browser enters the existing WorkOS sign-in flow
      And protected account access requires successful authentication
      And successful authentication establishes a new valid session
      And the existing linked UAD user identity is preserved
      And signing in alone creates no account, validation cycle or credit debit
