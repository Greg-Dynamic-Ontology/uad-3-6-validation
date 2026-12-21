@IT-96
Feature: Recover validation credits after unexpected process termination
  # IT-81, IT-87 and IT-84. A timeout alone cannot establish that a worker has stopped.
  Background:
    Given a purchased lot of 500 credits and an isolated validation service
    And a paid initial attempt committed its cycle, request, entitlement and debit of 1

  @IT-96R1
  Rule: Resolve interrupted attempts without double spending or restoring credits

    @IT-96R1S1
    Scenario: Recover a confirmed abandoned attempt with no actionable result
      Given the process terminated before it saved a result
      And recovery has established that no worker can complete the original attempt
      When two recovery workers process the abandoned attempt after restart
      Then the failed attempt, cancelled cycle, reversed entitlement and single restoration commit together
      And the available balance is 500 with one debit and one linked restoration
      And repeating recovery creates no further financial effect

    @IT-96R1S2
    Scenario: Preserve a committed result when the response is lost
      Given an actionable result and the completed attempt committed before termination
      When the customer retries the original request after restart
      Then the original result is returned for the same cycle
      And no restoration or second debit is recorded
      And 499 credits remain available

    @IT-96R1S3
    Scenario: Protect an active worker during recovery
      Given the original worker may still complete the attempt
      When recovery observes an overdue running attempt
      Then no restoration, replacement debit or duplicate execution is authorized
      And the unresolved attempt is visible to an authorized operator

    @IT-96R1S4
    Scenario: Never restore an extra credit for an interrupted covered resubmission
      Given the initial attempt produced an actionable result
      And a covered resubmission stopped without a result or a new debit
      When recovery resolves the abandoned resubmission twice
      Then the original entitlement and debit remain intact
      And 499 credits remain available without a restoration
