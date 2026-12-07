@IS-4
Feature: Protect payment secrets and sensitive information
  As a UAD operator
  I want payment credentials and sensitive information protected
  So that payment integration does not expose customer or merchant secrets

  # New security iteration referencing IT-78 and ADR-0023.
  # This feature does not select a secret-management product.
  # It does not claim that provider-hosted checkout alone establishes
  # compliance with every applicable payment-security obligation.

  Background:
    Given card entry is performed by the payment provider
    And UAD uses server-side credentials for privileged provider operations

  @IS-4R1
  Rule: UAD does not collect or persist payment-card secrets

    @IS-4R1S1
    Scenario: Keep card entry on the provider-hosted surface
      When a customer purchases validation credits
      Then UAD directs card entry to the approved provider-hosted surface
      And UAD does not provide its own card-number or card-security-code fields
      And UAD retains provider references rather than raw card credentials

    @IS-4R1S2
    Scenario: Reject unexpected raw card credentials
      Given a caller sends raw card credentials to a UAD purchase endpoint
      When UAD processes the request
      Then those credentials are not accepted as purchase inputs
      And they are not persisted in application records or logs
      And they are not echoed in the response

  @IS-4R2
  Rule: Privileged provider credentials remain server-side and access-controlled

    @IS-4R2S1
    Scenario: Keep provider secrets out of customer-visible content
      Given UAD has a configured provider credential or notification-signing secret
      When it renders a page, returns an API response, or serves client assets
      Then the secret is absent from that content
      And customer-visible configuration contains no privileged provider credential

    @IS-4R2S2
    Scenario: Obtain secrets through approved protected configuration
      When a payment environment is configured
      Then privileged secrets are obtained through an approved protected mechanism
      And real secrets are not embedded in tracked source, feature files, fixtures, or setup files
      And access is limited to authorized operators and required service identities

    @IS-4R2S3
    Scenario: Keep test credentials separate from production
      Given a payment operation is configured for one environment
      When its provider credentials are selected
      Then credentials from another environment are not substituted as a fallback
      And a configuration mismatch prevents the affected payment operation
      And the diagnostic does not disclose credential values

    @IS-4R2S4
    Scenario: Replace a compromised provider secret
      Given an authorized operator replaces a provider secret
      When the approved rotation procedure completes
      Then the active integration uses the replacement secret
      And the retired secret cannot authorize new operations
      And unresolved purchases remain available for trusted reconciliation
      And rotation evidence does not contain either secret value

  @IS-4R3
  Rule: Diagnostics retain useful evidence without exposing secrets

    @IS-4R3S1
    Scenario Outline: Exclude sensitive values from diagnostic output
      Given a payment operation encounters an error
      When UAD produces <output>
      Then the output excludes provider secrets and raw card credentials
      And it excludes authentication tokens and reusable session credentials
      And it retains safe identifiers sufficient to investigate the operation

      Examples:
        | output                  |
        | application logs        |
        | customer error messages |
        | exception diagnostics   |
        | regression evidence     |