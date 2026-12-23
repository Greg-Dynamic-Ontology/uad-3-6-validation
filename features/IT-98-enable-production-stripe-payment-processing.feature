@IT-98
Feature: Enable controlled production Stripe payment processing for UAD
  As a release owner
  I want to distinguish safe checkout configuration from verified financial outcomes
  So that enabling live sales cannot mix test and customer funds

  # IS-9 credentials, IT-78 catalog, IT-82 settlement, IT-83 refunds,
  # IT-84 and IT-91 through IT-96 recovery, IT-97 authorization.
  # Use isolated fixtures and simulated live metadata in automation.
  # Pre-commit: docs/methodology/otdd-development-flow.md (Two-phase regression).
  # Preserve IT-82 checkout and settlement, including failed payouts without revoking credits.
  # Manual evidence: tests/live-tests-lqas/lqas_it_98_live_stripe_integration.md

  Background:
    Given the approved merchant, environment and IT-78 package catalog are configured
    And the acceptance harness intercepts provider traffic before any live network call

  @IT-98R1
  Rule: Separate sandbox and production activity

    @IT-98R1S1
    Scenario Outline: Bind checkout to one environment
      Given an authorized billing user with a valid package and checkout enabled in <mode>
      When the user starts checkout
      Then the request uses only the configured <mode> merchant credentials and price
      And the purchase records that merchant and mode before redirect

      Examples:
        | mode       |
        | sandbox    |
        | production |

    @IT-98R1S2
    Scenario Outline: Reject inconsistent provider evidence
      Given an unpaid production purchase
      When otherwise valid payment evidence refers to <mismatch>
      Then no credit or paid status is recorded
      And a redacted exception identifies the mismatch for investigation

      Examples:
        | mismatch                    |
        | a sandbox transaction       |
        | a different merchant        |
        | a different customer order  |

    @IT-98R1S3
    Scenario: Prevent live traffic during automated regression
      Given a regression job is accidentally supplied a live configuration
      When the job requests real provider access
      Then it stops before transmitting any provider request
      And it reports no production verification

  @IT-98R2
  Rule: Enable live checkout only with verified server configuration

    @IT-98R2S1
    Scenario Outline: Fail closed without disrupting unrelated work
      Given a production deployment with <problem>
      When the server evaluates checkout readiness
      Then new live checkout is unavailable without prompting for credentials
      And the reason is visible to authorized operations staff without exposing secrets
      And authorized users can still read existing report histories

      Examples:
        | problem                                  |
        | no server API key                        |
        | a sandbox API key                        |
        | a key for another merchant               |
        | no live endpoint signing secret          |
        | an unverified merchant configuration     |

    @IT-98R2S2
    Scenario: Keep credentials private across rotation
      Given a server credential has been replaced through the approved IS-9 process
      When the server restarts and a provider operation fails
      Then the server uses only the replacement credential for that operation
      And neither credential appears in browser responses, logs, SQLite, RDF or evidence

  @IT-98R3
  Rule: Verify notifications before fulfilling purchases

    @IT-98R3S1
    Scenario: Receive a verified paid checkout event
      Given an unpaid purchase and a matching captured payment
      When the live HTTPS endpoint receives the original body signed with its own secret
      Then it verifies the signature and timestamp before accepting the event
      And it acknowledges success only after durable receipt or processing
      And the matching purchase receives exactly one package entitlement

    @IT-98R3S2
    Scenario Outline: Reject invalid notifications
      When the webhook receives a request with <defect>
      Then it returns a client error without accepting the event
      And no financial state changes

      Examples:
        | defect                          |
        | a missing signature             |
        | the sandbox endpoint signature  |
        | a modified request body         |
        | a stale signature timestamp     |

    @IT-98R3S3
    Scenario: Wait for confirmed funds on delayed payment
      Given checkout completed with an unpaid payment status
      When the customer returns to the success page
      Then no credits are issued
      When verified successful payment evidence arrives later
      Then the matching purchase is credited exactly once

    @IT-98R3S4
    Scenario: Recover from a failed receipt write
      Given the webhook cannot durably record or process a valid notification
      When Stripe delivers it
      Then the endpoint returns a retryable server error without a partial grant
      When delivery succeeds after recovery
      Then the purchase is fulfilled once

  @IT-98R4
  Rule: Sell only the approved live packages

    @IT-98R4S1
    Scenario: Match the live catalog to the server
      Given each enabled IT-78 package maps to an active live Stripe product and price
      When the server evaluates each package for checkout
      Then the displayed terms, stored order and Stripe request agree on amount and currency
      And the server records the approved credit quantity for that package

    @IT-98R4S2
    Scenario Outline: Block an unsafe sale
      Given a package request with <problem>
      When checkout is requested
      Then no payable session or credit grant is created
      And the affected package is identified without exposing credentials

      Examples:
        | problem                         |
        | a missing live price mapping    |
        | an inactive product or price    |
        | a sandbox price                 |
        | an unexpected amount            |
        | an unexpected currency          |
        | a client-modified credit count  |

    @IT-98R4S3
    Scenario: Reject a mismatched capture
      Given a verified capture whose amount or currency differs from the stored order
      When fulfillment runs
      Then the discrepancy is referred for reconciliation without granting credits

  @IT-98R5
  Rule: Prevent duplicate charges and grants

    @IT-98R5S1
    Scenario: Recover a checkout request after a lost response
      Given Stripe accepted a checkout request but its response was lost
      When the customer retries the same purchase
      Then the same purchase identity and idempotency key are reused for the same request
      And at most one payable session exists for that purchase

    @IT-98R5S2
    Scenario Outline: Apply one capture once
      Given a matching captured payment
      When fulfillment receives <deliveries>
      Then one paid purchase and one credit grant exist in SQLite
      And the account balance increases by the package quantity exactly once
      And the derived financial record refers to that same grant

      Examples:
        | deliveries                                      |
        | the same event twice                            |
        | distinct events for the same payment            |
        | concurrent webhook and reconciliation evidence  |
        | success followed by an older unpaid event       |

    @IT-98R5S3
    Scenario: Distinguish separate purchase intentions
      Given two independently authorized purchases of the same package
      When each has its own verified capture
      Then each purchase receives its own grant exactly once

  @IT-98R6
  Rule: Reconcile the complete financial lifecycle

    @IT-98R6S1
    Scenario: Recover a missed notification with GraphDB unavailable
      Given a captured payment with no delivered notification
      And GraphDB is unavailable
      When authorized reconciliation confirms the payment
      Then SQLite commits the purchase, grant and pending publication together
      When GraphDB returns and synchronization runs twice
      Then RDF reflects one purchase and one grant without a second balance change

      @IT-98R6S2
    Scenario Outline: Reconcile a refund against the original purchase
      Given an approved eligible refund with the refundable credits held under IT-83
      When the verified provider outcome is <outcome>
      Then the held credits are <disposition>
      And replaying that evidence does not change the resulting balance
      And used credits and unrelated purchases remain unchanged

      Examples:
        | outcome             | disposition                         |
        | successful          | removed once from the entitlement   |
        | definitively failed | released once                       |
        | uncertain           | kept unavailable pending recovery   |

    @IT-98R6S3
    Scenario: Verify paid validation consumption
      Given a purchased credit is next to be consumed under the applicable credit policy
      When an authorized user starts a new paid cycle and makes a covered resubmission
      Then the originating purchase is traceable to one debit for that cycle
      And the covered resubmission causes no extra debit

    @IT-98R6S4
    Scenario: Reconcile settlement separately from entitlement
      Given a captured charge and its provider balance transaction
      When finance reconciles the payout batch including fees, refunds and adjustments
      Then the recorded net and currency agree with the provider payout
      And pending or failed payouts remain separately identified
      And payout status alone never changes customer credits

    @IT-98R6S5
    Scenario: Separate sandbox results from production evidence
      Given all sandbox acceptance cases passed
      When a production review lacks a genuine refund or completed payout
      Then the missing stage remains explicitly pending
      And the full live procedure cannot be recorded as GREEN

  @IT-98R7
  Rule: Suspend and resume new live sales without losing existing obligations

    @IT-98R7S1
    Scenario: Suspend new checkout only
      Given an operator explicitly authorized to suspend live sales
      When the operator records a reason and suspends new sales
      Then both browser and direct API requests for new live checkout are refused
      And the actor, time, reason and state change are audited
      And existing paid credits remain usable

    @IT-98R7S2
    Scenario: Settle in-flight activity during suspension
      Given a checkout session issued before suspension is paid
      When payment notifications and recovery jobs run during suspension
      Then the confirmed payment is fulfilled once
      And existing refund, reconciliation and publication workflows remain available

    @IT-98R7S3
    Scenario Outline: Prevent unsafe resumption
      Given live checkout is suspended
      When resumption is attempted with <condition>
      Then checkout remains suspended and the attempt is audited

      Examples:
        | condition                            |
        | no explicit resumption grant         |
        | failed merchant verification         |
        | an invalid catalog                   |
        | an unverified webhook configuration  |

    @IT-98R7S4
    Scenario: Resume after authorized review
      Given sales are suspended and configuration checks now pass
      When an authorized operator records approval and resumes sales
      Then the change is audited with actor, time and reason
      And only newly requested purchases start checkout
      And no previously rejected checkout is replayed
