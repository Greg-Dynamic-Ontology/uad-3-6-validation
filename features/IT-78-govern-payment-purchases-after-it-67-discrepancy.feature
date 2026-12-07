@IT-78
Feature: Govern payment purchases after the IT-67 feature discrepancy
  As a UAD project owner
  I want payment requirements to be explicit and traceable in a new iteration
  So that customer purchases are governed without rewriting project history

  # Historical context:
  # The file named IT-67-purchase-validation-credit-packages.feature
  # currently declares IT-76 and describes GraphDB startup behavior.
  # Existing IT-67 payment tests and payment implementation also exist.
  # This discrepancy must remain visible in project history.
  #
  # IT-78 establishes the current payment requirements in a new iteration.
  # It does not replace, rename, or rewrite historical feature files,
  # test files, implementation files, or setup files.
  #
  # Earlier iterations and decisions:
  # IT-44: customer-account billing authorization.
  # IT-45: payment collection and validation-credit management.
  # IT-67: existing payment implementation and acceptance-test lineage.
  # IT-69: refunds, disputes, and account financial history.
  # IT-76: GraphDB startup availability and recovery.
  # ADR-0022: proposed MVP commercialization scope.
  # ADR-0023: proposed payment-processor and business-bank architecture.
  #
  # Scope:
  # Preserve and verify the existing payment behaviors under an explicit
  # current feature, with traceability to earlier iteration evidence.
  # Existing matching tests may supply evidence without being renamed.
  # New tests are required only where current requirements lack coverage.
  # An already implemented scenario may begin GREEN.
  #
  # This feature does not select a payment processor, configure a bank
  # account, define payout policy, introduce promotional grants, or change
  # refund policy. Those changes require their own governing iteration.
  #
  # The package values below carry forward the existing implemented catalog.
  # They do not introduce the illustrative $50 package from ADR-0023.
  #
  # Test-provider evidence establishes application behavior only.
  # It does not establish that production payments or payouts work.

  Background:
    Given validation credits belong to a customer account
    And credit purchases require billing authority in that account
    And package quantity, price, and currency are controlled by the server
    And payment records are distinguishable from validation-credit records
    And browser navigation is not evidence of captured payment

  @IT-78R1
  Rule: The new iteration preserves historical requirements and evidence

    @IT-78R1S1
    Scenario: Record the discrepancy without replacing earlier iterations
      Given the historical IT-67 payment feature filename contains IT-76 startup requirements
      And existing payment tests identify IT-67 scenarios
      When the current payment requirements are reconciled
      Then IT-78 records the discrepancy and its relationship to IT-67
      And IT-76 remains identified as the GraphDB startup iteration
      And no historical feature, test, implementation, or setup file is overwritten
      And the discrepancy is not concealed by renaming historical evidence

    @IT-78R1S2
    Scenario: Reuse existing payment evidence with explicit traceability
      Given an existing IT-67 test verifies a requirement retained by IT-78
      When acceptance evidence for IT-78 is recorded
      Then the evidence identifies the applicable IT-78 scenario
      And it identifies the original IT-67 test
      And it records the observed test result
      And the original test identity and assertions remain unchanged
      And missing coverage is identified separately
      And historical passing results are not represented as a new test run

  @IT-78R2
  Rule: Purchases use explicit server-controlled package terms

    @IT-78R2S1
    Scenario Outline: Offer the existing credit packages
      Given an authorized billing user is viewing the package catalog
      When the service presents package "<package_id>"
      Then the package contains <credits> validation credits
      And its price is <price_cents> United States cents
      And its currency is "USD"
      And viewing the package does not initiate payment or issue credits

      Examples:
        | package_id       | credits | price_cents |
        | uad-credits-100   | 100     | 50000       |
        | uad-credits-500   | 500     | 210000      |
        | uad-credits-1000  | 1000    | 400000      |

    @IT-78R2S2
    Scenario: Preserve accepted terms after a catalog change
      Given a customer has accepted a recorded package quote
      When the current catalog price changes
      Then the accepted quote retains its original quantity, price, and currency
      And the accepted quote retains its catalog version
      And the purchase uses those recorded accepted terms

    @IT-78R2S3
    Scenario Outline: Reject customer-supplied changes to governed terms
      Given a customer is creating or accepting a package quote
      When the request attempts to override the server-controlled <term>
      Then the request is rejected
      And no altered purchase terms are accepted
      And no payment or credit issuance occurs

      Examples:
        | term     |
        | quantity |
        | price    |
        | currency |

    @IT-78R2S4
    Scenario: Permit an approved package above the former retail limit
      Given the server catalog offers a package priced above 150000 United States cents
      And the customer meets the account billing prerequisites
      When the customer accepts that package
      Then the former 150000-cent retail limit does not reject the approved package
      And the recorded purchase retains the approved package terms

  @IT-78R3
  Rule: Hosted checkout requires account authorization and a configured provider

    @IT-78R3S1
    Scenario: Start checkout for an authorized account purchase
      Given the caller has billing authority in the selected customer account
      And the caller has accepted a package quote for that account
      And a payment-provider adapter is configured
      When the caller requests hosted checkout
      Then a durable pending purchase identifies the account and authorized actor
      And the purchase identifies the accepted quote
      And the provider receives the recorded purchase terms
      And the customer receives a provider-hosted checkout destination
      And checkout initiation does not issue validation credits
      And UAD does not collect or store payment-card numbers or security codes

    @IT-78R3S2
    Scenario: Reject checkout without account billing authority
      Given the caller lacks billing authority in the requested customer account
      When the caller requests checkout for that account
      Then checkout is denied
      And the provider is not asked to initiate payment
      And no validation credits are issued

    @IT-78R3S3
    Scenario: Reuse checkout when the same purchase request is retried
      Given a checkout outcome is recorded for an account and purchase request key
      When the same authorized account repeats that request with the same terms
      Then the recorded purchase and checkout outcome are returned
      And no second checkout is initiated
      And the request does not create duplicate purchases or credits

    @IT-78R3S4
    Scenario: Reject reuse of a purchase request key with different terms
      Given a purchase request key identifies a recorded quote in an account
      When that account reuses the key for different purchase terms
      Then the conflicting request is rejected
      And the original purchase remains unchanged

    @IT-78R3S5
    Scenario: Report unavailable checkout when no provider is configured
      Given no payment-provider adapter is configured
      When an authorized customer requests a new checkout
      Then the service returns an actionable unavailable-checkout outcome
      And it does not fabricate a checkout destination
      And it does not claim that payment succeeded
      And it does not issue validation credits

  @IT-78R4
  Rule: Only verified captured payment authorizes purchased-credit issuance

    @IT-78R4S1
    Scenario: Issue the accepted package after verified capture
      Given a pending purchase identifies an accepted quote and customer account
      When a trusted provider assessment confirms captured payment
      And the payment matches the purchase identity, amount, currency, and merchant environment
      Then the full quoted credit quantity is issued to that customer account exactly once
      And the issuance identifies the purchase and captured payment
      And merchant processing fees do not reduce the quoted credit quantity
      And credit issuance does not wait for a later bank payout
      And the result does not claim that a bank payout has completed

    @IT-78R4S2
    Scenario Outline: Preserve the balance when payment is not captured
      Given a pending purchase has issued no validation credits
      When its verified payment outcome is "<outcome>"
      Then the purchase does not issue validation credits
      And the account credit balance remains unchanged
      And the recorded purchase outcome does not claim captured payment

      Examples:
        | outcome                 |
        | pending                 |
        | declined                |
        | canceled                |
        | authorized but uncaptured |

    @IT-78R4S3
    Scenario: Do not trust a browser success redirect
      Given a purchase has no verified captured payment
      When the browser returns through a success destination
      Then the redirect does not authorize credit issuance
      And the account balance remains unchanged
      And payment status requires independent provider verification

    @IT-78R4S4
    Scenario: Reject an unauthenticated payment notification
      Given a payment notification cannot be authenticated
      When the service receives the notification
      Then the notification does not change the purchase to paid
      And it does not issue credits
      And rejection evidence excludes payment secrets and credentials

    @IT-78R4S5
    Scenario Outline: Hold inconsistent capture evidence for reconciliation
      Given a provider reports captured payment for a recorded purchase
      When the verified evidence conflicts with the recorded <identity_or_term>
      Then the purchase is held for reconciliation
      And no validation credits are issued from that evidence
      And the discrepancy remains traceable to the purchase

      Examples:
        | identity_or_term    |
        | purchase reference  |
        | amount              |
        | currency            |
        | merchant environment |

    @IT-78R4S6
    Scenario: Apply repeated capture notifications only once
      Given a captured payment has already issued its purchased credits
      When repeated or concurrent notifications identify that same payment
      Then no additional credit issuance occurs
      And different notification identifiers do not create another entitlement
      And an older pending notification does not undo confirmed capture
      And the original purchase and issuance remain traceable

  @IT-78R5
  Rule: Recovery preserves durable purchase and credit integrity

    @IT-78R5S1
    Scenario: Recover captured payment after a missed notification
      Given a provider captured payment for a recorded purchase
      And the capture notification was not applied
      When the application restarts and reconciles the purchase with the provider
      Then verified matching capture can complete the purchase
      And the purchased credits are issued exactly once
      And the recovered outcome retains the original purchase identity

    @IT-78R5S2
    Scenario: Avoid partial payment confirmation
      Given verified capture is being applied to a purchase
      When storage fails before confirmation and credit issuance are committed
      Then no partial confirmation is exposed as a completed credit purchase
      And retrying the operation can complete it safely
      And the final committed outcome contains one credit issuance

    @IT-78R5S3
    Scenario: Recover receipt delivery without repeating financial operations
      Given payment confirmation and credit issuance are committed
      And receipt delivery or presentation failed
      When the authorized customer retries receipt retrieval
      Then the receipt identifies the existing purchase and accepted terms
      And no new payment is initiated
      And no additional credits are issued

    @IT-78R5S4
    Scenario: Retain account-scoped purchase provenance
      Given a purchase has completed
      When its authorized billing user retrieves the purchase evidence
      Then the evidence identifies the customer account and purchasing actor
      And it identifies the accepted quote and catalog version
      And it identifies the provider payment and resulting credit issuance
      And another account cannot retrieve that evidence without authorization

  @IT-78R6
  Rule: Acceptance evidence distinguishes application behavior from live payment readiness

    @IT-78R6S1
    Scenario: Identify the limits of test-provider evidence
      Given payment scenarios have passed using a controlled test provider
      When IT-78 acceptance evidence is reported
      Then the evidence identifies that provider as a test provider
      And it states which application behaviors were verified
      And it does not claim that a production processor is connected
      And it does not claim that a business bank account received funds

    @IT-78R6S2
    Scenario: Keep unresolved commercialization work visible
      Given IT-78 payment requirements have been assessed
      When remaining commercialization work is recorded
      Then processor selection and live integration remain separately identifiable
      And bank connection and payout verification remain separately identifiable
      And introductory grants remain governed by their onboarding requirements
      And refunds and disputes remain linked to IT-69
      And RDF financial-provenance integration remains an explicit architecture decision
      And IT-78 completion alone is not presented as complete commercialization readiness