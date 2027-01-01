@IT-101
Feature: Extend the UAD host API to reconcile validation submissions
  As an authorized deployment test runner
  I want to retrieve an accepted validation cycle using its stable request key
  So that I can recover an outstanding submission after a restart without resubmitting XML or consuming another credit

  # Extends the existing authenticated validation-cycle API.
  # Supports IT-100R11S5 and preserves IT-97, IT-98 and IT-99 boundaries.
  # The proposed lookup is GET /validation-cycles/by-request-key/{request_key}
  # with customer_account_id identifying the authorized account.
  # IT-101 does not introduce a new submission or validation workflow.
  # Acceptance tests use isolated synthetic accounts, credits and storage.
  # Hosted campaign execution is restricted to https://dynamicontology.com/uad-qa.
  # Production deployment and direct worker access to the application database are out of scope.

  Background:
    Given the existing UAD validation-cycle API in an isolated test environment
    And all test accounts, credits and validation records are synthetic

  @IT-101R1
  Rule: Resolve the original request key to its durable validation cycle

    @IT-101R1S1
    Scenario Outline: Retrieve an accepted validation cycle by its request key
      Given a validation was accepted for an authorized account using an Idempotency-Key
      And its authoritative request record identifies its validation cycle
      And the validation is <stage>
      When the authorized runner requests the cycle using the original account and request key
      Then the host returns HTTP 200 with the customer_account_id, request_key and validation_cycle_id
      And those identifiers match the original accepted submission
      And no XML or report content is required or returned by the lookup

      Examples:
        | stage       |
        | in progress |
        | completed   |

    @IT-101R1S2
    Scenario: Preserve request identity across a host restart
      Given the host durably accepted a validation with a stable request key
      And the original submission response was lost
      When the host restarts and the runner looks up the original account and request key
      Then the host identifies the same validation cycle from its persistent records
      And the worker does not need the original submission response or a new XML submission

    @IT-101R1S3
    Scenario Outline: Distinguish absence from unavailable evidence
      Given an authorized request-key lookup encounters <condition>
      When the host attempts to resolve the request
      Then it returns <response> without inventing a validation cycle identifier
      And the response does not authorize resubmission

      Examples:
        | condition                                         | response                     |
        | no matching accepted cycle in the account         | HTTP 404 Not Found            |
        | retained submission without an accepted cycle     | HTTP 404 Not Found            |
        | authoritative request storage is unavailable      | HTTP 503 Service Unavailable |

  @IT-101R2
  Rule: Protect request-key reconciliation and preserve the existing credit lifecycle

    @IT-101R2S1
    Scenario: Authorize the account and service identity before lookup
      Given UAD_DEPLOYMENT_TEST_RUNNER has an active QA service grant for its assigned account
      When it looks up a request key accepted for that account
      Then it can retrieve only the authorized account's matching cycle
      And knowing a request key alone does not grant access

    @IT-101R2S2
    Scenario Outline: Deny unauthorized reconciliation
      Given a request-key lookup is attempted by <actor>
      When the host checks the requested account and environment
      Then access is denied before protected request or cycle information is disclosed
      And no validation, credit or account state changes

      Examples:
        | actor                                               |
        | an unauthenticated caller                           |
        | a runner with a revoked QA grant                    |
        | a QA runner requesting another account's cycle      |
        | a QA runner attempting to access production         |

    @IT-101R2S3
    Scenario: Scope identical request keys to their respective accounts
      Given two independent accounts have accepted submissions using the same request key
      When an authorized caller looks up that key for its own account
      Then only the cycle belonging to that account is returned
      And no information about the other account is disclosed

      @IT-101R2S4
    Scenario: Keep reconciliation read-only
      Given an accepted submission has an existing credit and validation history
      When the runner repeats the authorized request-key lookup
      Then every successful lookup returns the same account, request key and cycle identifier
      And no additional cycle, submission, validation run or credit debit is created
      And ordinary submission, result retrieval and billing authorization remain unchanged

  @IT-101R3
  Rule: Reconcile the independent worker through the hosted API before continuing a campaign

    @IT-101R3S1
    Scenario: Recover a lost submission response through the host API
      Given the worker has durably saved the stable request key for case M before submission
      And the host has accepted M but its submission response never reached the worker
      When a replacement worker reconciles M through the authenticated request-key lookup
      Then it retrieves the existing cycle identifier without direct application database access
      And it retrieves the correlated final result through the existing cycle API
      And the host records only one submission and its ordinary credit charge for M
      And the worker durably records receipt of that result and the next eligible dispatch time
      And M+1 is not submitted before the configured post-receipt delay has elapsed

    @IT-101R3S2
    Scenario Outline: Pause when the hosted lookup cannot establish an authoritative match
      Given the restarted worker has an outstanding case with a durable request key
      When reconciliation through the host API encounters <condition>
      Then the worker pauses the campaign without resubmitting that case or starting its successor
      And it does not record an unverified final result or start the post-receipt delay

      Examples:
        | condition                                      |
        | no matching accepted cycle                     |
        | an authorization denial                        |
        | host unavailable or lookup times out           |
        | a malformed lookup response                    |
        | a returned account or request key mismatch      |
        | a conflicting previously recorded cycle ID      |
