@IS-2
Feature: Protect customer payment operations
  As a customer-account owner
  I want payment operations restricted to authorized account users
  So that another person cannot purchase, inspect, or alter my account's transactions

  # New security iteration referencing IT-44, IT-67, IT-69, and IT-78.
  # Earlier feature, code, test, and setup files remain historical records.
  # Existing tests may provide evidence through explicit traceability.
  # This feature does not redefine account roles or package prices.

  Background:
    Given customer identity is established through WorkOS
    And account billing permissions are evaluated by UAD
    And purchase terms are controlled by the server

  @IS-2R1
  Rule: Every payment operation enforces current account authorization

    @IS-2R1S1
    Scenario: Reject an unauthenticated payment operation
      Given a request has no valid authenticated identity
      When it attempts to create a quote, accept a quote, or start checkout
      Then the operation is denied
      And no payment-provider operation is initiated
      And no credits are issued

    @IS-2R1S2
    Scenario: Reject an operation without billing permission
      Given a user is authenticated
      But the user lacks the required billing permission in the requested account
      When the user requests a protected payment operation
      Then the operation is denied
      And the account's financial state remains unchanged

    @IS-2R1S3
    Scenario: Prevent access through another account's transaction identifier
      Given a user has billing permission in one account
      And a quote, purchase, or receipt belongs to another account
      When the user supplies that object's identifier
      Then the service denies access to the other account's object
      And it does not disclose the object's financial details
      And it does not alter either account's financial state

    @IS-2R1S4
    Scenario: Recheck permission after billing access is removed
      Given a user previously had billing permission
      And that permission has been removed
      When the user submits a new protected payment request
      Then the request is evaluated against current permission
      And possession of an earlier quote or browser session does not restore permission
      And the unauthorized operation is denied

  @IS-2R2
  Rule: Browser requests cannot forge payment authority or purchase terms

    @IS-2R2S1
    Scenario: Reject a forged browser payment request
      Given payment operations use browser-session authentication
      When a state-changing request fails the application's request-forgery protections
      Then the request is rejected before any payment side effect
      And no purchase is accepted or credits issued

    @IS-2R2S2
    Scenario Outline: Reject alteration of accepted purchase terms
      Given an account has a recorded accepted quote
      When a request attempts to substitute its <term>
      Then the service rejects the conflicting request
      And the recorded accepted quote remains unchanged
      And no payment is initiated using the substituted term

      Examples:
        | term               |
        | customer account   |
        | package quantity   |
        | price              |
        | currency           |
        | quote identity     |

    @IS-2R2S3
    Scenario: Bind retry identity to the authorized account and purchase
      Given a request key identifies a purchase in one account
      When a request attempts to reuse that key to access another account's purchase
      Then the original purchase is not disclosed or modified
      And retry handling does not bypass account authorization

  @IS-2R3
  Rule: Hosted checkout destinations come from trusted provider integration

    @IS-2R3S1
    Scenario: Reject an untrusted checkout destination
      Given the configured provider integration has an approved checkout-destination policy
      When a checkout response supplies a destination outside that policy
      Then UAD does not redirect the customer to that destination
      And UAD records an integration failure without issuing credits
      And a customer-supplied URL cannot override the policy