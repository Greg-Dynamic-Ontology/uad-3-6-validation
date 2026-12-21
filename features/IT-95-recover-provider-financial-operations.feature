@IT-95
Feature: Recover provider operations across SQLite commit boundaries
  # IT-67, IT-78, IT-82, IT-83 and IS-7. No live payments or real customer data.
  Background:
    Given an authorized billing administrator and an isolated SQLite store
    And the configured merchant adapter uses a controlled sandbox transport without a provider override

  @IT-95R1
  Rule: Recover checkout when the provider response was lost

    @IT-95R1S1
    Scenario: Recover the original checkout without a stored session ID
      Given a keyed checkout reservation committed for a 500-credit quote
      And the provider created the session before the process stopped without saving its ID
      When the same account retries after restart
      Then recovery uses the original purchase identity and provider idempotency scope
      And only one matching checkout is linked after verifying merchant, environment, destination and accepted terms
      And no credits are issued until capture is verified
      When verified capture and reconciliation race
      Then one issuance of 500 credits is committed and recoverable

    @IT-95R1S2
    Scenario: Refuse ambiguous checkout recovery
      Given a pending purchase has no recorded session ID
      When the provider cannot uniquely bind the session to that purchase and merchant
      Then the purchase remains unresolved with an authorized review path
      And no checkout link, second charge or credit issuance is created

  @IT-95R2
  Rule: Configured refund and dispute processing must survive interruption

    @IT-95R2S1
    Scenario: Use the configured adapter for an authorized refund
      Given 500 purchased credits and a valid request to refund 10
      When the administrator requests that refund through the application
      Then an independent SQLite reader sees the committed hold and 490 available before provider dispatch
      And the provider receives one request for the verified amount under a stable merchant-scoped identity
      And replaying the request creates no second hold or refund

    @IT-95R2S2
    Scenario Outline: Reconcile a refund without a saved provider refund ID
      Given a refund hold of 10 from 500 credits committed before an interrupted dispatch
      When the configured adapter verifies <outcome> against the original merchant, payment, request and amount
      And reconciliation is repeated after restart
      Then the refund is <state> with <balance> available credits
      And recovery issues no duplicate provider request, completion or release

      Examples:
        | outcome                           | state     | balance |
        | confirmed full requested refund   | completed | 490     |
        | definitive failure with zero paid | failed    | 500     |
        | unavailable or ambiguous evidence | held      | 490     |

    @IT-95R2S3
    Scenario Outline: Route verified notifications through the configured adapter
      Given a matching purchase with <prerequisite>
      When the sandbox delivers the same signed <notification> twice through the application
      Then exactly one <effect> is committed with the original financial identity
      And the change is recoverable after restart without provider redispatch

      Examples:
        | prerequisite        | notification       | effect             |
        | a refund hold       | refund success     | refund completion  |
        | unused credits      | dispute opening    | dispute hold       |
        | an open dispute     | payment retained   | dispute release    |
        | an open dispute     | payment reversed   | dispute removal    |

    @IT-95R2S4
    Scenario: Fail closed on mismatched provider evidence
      Given a refund hold belongs to merchant A in the sandbox
      When a notification signed for another merchant references the same request key
      Then no terminal financial transition or publication is created
      And the hold remains available for authorized reconciliation
