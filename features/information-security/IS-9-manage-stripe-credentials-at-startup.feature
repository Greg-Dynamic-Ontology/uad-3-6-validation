@IS-9
Feature: Manage Stripe credentials at UAD startup
  As a UAD operator
  I want to supply Stripe credentials once for the intended merchant and environment
  So that checkout, payment verification and reconciliation use only authorized credentials

  # New iteration. IS-8 and IT-82 remain historical records.
  # IS-8R1-R3 govern prompting, credential lifetime and shared deployment safeguards.
  # IT-82R1S1-S4 govern checkout, verified capture, reconciliation and unavailable operations.
  # IT-82R3 separates sandbox evidence from authorized production verification.
  # ADR-0024, IS-4 and IS-3 govern protected settings, diagnostics and provider trust.
  # Existing evidence can be reused through explicit scenario traceability.
  #
  # Local operators may retrieve secrets manually from mSecure. UAD never needs
  # the vault password or a direct vault integration. Holding values in memory
  # and masking their display do not establish encryption of process memory.
  # Use synthetic secrets and isolated stores in automated acceptance tests.
  # These scenarios authorize no live checkout, charge, refund or payout.

  Background:
    Given UAD uses the IS-8 startup settings loader
    And the Stripe API key setting is "UAD_PAYMENT_PROVIDER_API_KEY"
    And the Stripe webhook signing secret setting is "UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET"

  @IS-9R1
  Rule: Only the local launcher asks for missing Stripe credentials

    @IS-9R1S1
    Scenario Outline: Ask only for missing Stripe secrets at local startup
      Given the local launcher is configured for Stripe sandbox checkout and webhook verification
      And the operator has supplied <supplied> before startup
      When the operator starts UAD with the launcher
      Then the launcher requests <requested> without echoing secret input
      And it accepts each already supplied secret without asking again
      And it passes the supplied and entered values only to the intended UAD server process
      And it writes no secret to a file, registry entry, command line or command history

      Examples:
        | supplied                | requested                   |
        | neither secret          | both secrets                |
        | only the API key        | only the signing secret     |
        | only the signing secret | only the API key            |
        | both secrets            | no additional secret        |

    @IS-9R1S2
    Scenario: Cancel a local credential prompt safely
      Given the local launcher has collected the Stripe API key
      When the operator cancels the signing secret prompt
      Then the launcher reports cancellation without displaying either credential
      And it does not start a partially configured server
      And it discards the values collected for that launch

    @IS-9R1S3
    Scenario: Start locally without Stripe
      Given payment processing is disabled
      When the operator starts UAD with the local launcher
      Then no Stripe credential is requested
      And no Stripe connection is attempted
      And the existing WorkOS startup requirements still apply

    @IS-9R1S4
    Scenario: Start without an interactive launcher
      Given Stripe is selected and a required Stripe secret is missing
      When a hosting platform or automated test starts UAD directly
      Then startup never waits for console input or interactive vault access
      And the diagnostic identifies the missing setting without exposing its value
      And each operation requiring that secret is unavailable
      And independently configured sign-in remains available

  @IS-9R2
  Rule: Bind Stripe access to the configured merchant, environment and purpose

    @IS-9R2S1
    Scenario: Use the configured sandbox merchant for hosted checkout
      Given "UAD_PAYMENT_PROVIDER" is "stripe"
      And "UAD_PAYMENT_ENVIRONMENT" is "sandbox"
      And "UAD_PAYMENT_MERCHANT_ACCOUNT_ID" identifies the approved sandbox merchant
      And the supplied sandbox API key has the required permissions
      When an authorized customer starts checkout for an accepted quote
      Then UAD verifies the merchant using the startup API key
      And it creates checkout only for the matching sandbox merchant
      And it never sends the signing secret as an API credential
      And checkout creation alone issues no credits

    @IS-9R2S2
    Scenario Outline: Refuse incompatible Stripe configuration
      Given Stripe is selected with <condition>
      When an authorized customer requests checkout
      Then UAD reports checkout as unavailable
      And no Checkout Session is created
      And no credits are issued
      And UAD does not switch credentials, environments or providers to obtain success

      Examples:
        | condition                                              |
        | a missing or unknown payment environment               |
        | a live API key in the sandbox                          |
        | a sandbox API key in production                        |
        | a publishable key supplied as the server API key       |
        | a blank API key                                        |
        | a missing merchant account identifier                  |
        | a merchant identity different from the configured one |
        | an API key without the required permissions            |

    @IS-9R2S3
    Scenario: Verify notifications with the secret for the receiving endpoint
      Given the startup signing secret belongs to the configured Stripe webhook endpoint
      When a notification arrives with a Stripe-Signature header
      Then UAD verifies the signature against the original request bytes using that secret
      And it never uses the API key to verify the signature
      And financial changes still require matching capture evidence under IS-3 and IT-82

    @IS-9R2S4
    Scenario Outline: Refuse unverifiable notifications
      Given the receiving endpoint has <condition>
      When Stripe payment evidence is submitted
      Then UAD does not acknowledge the evidence as verified
      And it neither marks a purchase paid nor issues credits
      And it does not try another endpoint's secret

      Examples:
        | condition                                               |
        | no signing secret                                       |
        | a blank signing secret                                  |
        | a signature generated with another endpoint's secret     |
        | a request body changed after signing                    |

    @IS-9R2S5
    Scenario: Refuse reconciliation without an authorized API key
      Given a purchase awaits reconciliation
      And the configured API key cannot retrieve payment evidence for the intended merchant
      When an authorized operator requests reconciliation
      Then UAD reports verification as unavailable
      And the purchase remains unresolved
      And no simulated capture, new charge or credit issuance occurs

  @IS-9R3
  Rule: Protect Stripe credentials throughout the server lifetime

    @IS-9R3S1
    Scenario: Remove Stripe secrets from the server environment after loading
      Given the operator supplied both Stripe secrets at startup
      When the settings loader finishes reading them
      Then neither secret remains in the UAD process environment
      And a subsequently started child process inherits neither secret
      And Stripe operations obtain credentials only from the protected startup settings
      And UAD does not persist either secret in customer data or configuration files

    @IS-9R3S2
    Scenario: Protect Stripe credentials during startup and operational failures
      Given a provider error contains synthetic credential values
      When UAD reports the failure and an operator inspects the settings
      Then neither secret appears in console output, logs, audit records or HTTP responses
      And the settings display masks both secret values
      And the failure can be investigated using a safe diagnostic identifier

    @IS-9R3S3
    Scenario: Replace Stripe credentials on restart
      Given UAD loaded a sandbox API key and signing secret at startup
      When the operator changes both environment values while UAD is running
      Then the running server continues to use its original settings
      When the operator restarts UAD with the replacement credentials
      Then the new server uses only the replacement credentials
      And it does not fall back to the previous credentials if verification fails
