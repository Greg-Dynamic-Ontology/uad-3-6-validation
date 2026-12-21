@IT-92
Feature: Protect financial writes and their recovery evidence
  # ADR-0027, IT-91R2, IS-7. A replayable ledger row can itself be the durable work record.
  Background:
    Given an isolated SQLite store with an authorized actor and valid prerequisites
    And recording substitutes for the provider and RDF destination

  @IT-92R1
  Rule: Each local transition commits all of its effects together

    @IT-92R1S1
    Scenario Outline: Interrupt each write of a financial transition
      Given a valid <transition> and an independent snapshot before the transition
      When a database error is injected after each successive write in separate runs and immediately before commit
      Then reopening the store shows none of the attempted changes to <records>
      And no publication for that transition or dependent provider dispatch has occurred
      When the same transition is retried successfully twice with its original identity
      Then the store contains exactly one committed effect on <records>
      And each required publication can be discovered from committed data after restart

      Examples:
        | transition                    | records                                           |
        | accept quote                  | accepted terms and quote state                    |
        | reserve keyed checkout        | purchase and account request mapping              |
        | confirm captured purchase     | purchase, issuance, lot, settlement and history    |
        | record capture mismatch       | reconciliation case and purchase state            |
        | activate invitation           | activation, membership, lot, grant and audit       |
        | grant verified signup credits | license eligibility, grant, lot and history        |
        | accept paid validation        | request, cycle, entitlement, attempt, lot and debit |
        | resume retained submission    | pending claim, request, attempt, lot and debit     |
        | save successful validation    | attempt, result, cycle and entitlement usage       |
        | compensate failed validation  | attempt, cycle, reversal, lot and restoration      |
        | reserve refund                | held quantity, request and history                 |
        | confirm refund                | provider identity, refund status and completion    |
        | release failed refund         | provider identity, release, lot and history        |
        | open dispute                  | dispute, lot, review and hold                      |
        | retain disputed payment       | resolution, release and lot                        |
        | reverse disputed payment      | resolution, removal and overlap evidence           |
        | transfer failed refund hold   | refund, dispute and linked history                 |
        | reconcile payout              | merchant payout, components and prior evidence     |
        | refresh payout arrangement    | prior and replacement arrangement status           |
        | save readiness verification   | procedure identity and verification evidence       |

    @IT-92R1S2
    Scenario: An acknowledgement is lost after SQLite commits
      Given the last available credit was consumed under a unique account request
      When the process terminates after commit before returning the response
      And two workers retry the same request after restart
      Then both identify the same committed cycle and one debit
      And exactly one logical debit remains discoverable for publication
      And the available balance is zero

    @IT-92R1S3
    Scenario: Competing operations cannot spend the same unit
      Given one refundable purchased credit remains
      When separate connections concurrently request a refund hold and a new paid validation
      Then only one operation reserves or spends the credit
      And the losing operation creates no financial effect or provider request
      And the ledger and lot both show zero available credits
