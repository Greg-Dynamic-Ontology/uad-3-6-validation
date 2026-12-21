@IT-91
Feature: Automate financial provenance synchronization, recovery and reconciliation
  As an authorized UAD operator
  I want committed financial events to remain traceable across outages and restarts
  So that I can identify incomplete or conflicting evidence without repeating financial effects

  # Extends IT-84 and IT-84F1 through IT-84F4 under ADR-0027 and IS-7.
  # Approved cadence: every 15 minutes and once nightly.
  # Acceptance tests use a controlled clock and an isolated RDF destination.
  Background:
    Given SQLite is the authoritative financial ledger
    And GraphDB stores the derived financial evidence
    And only authorized operators may inspect protected recovery details or apply corrections

  @IT-91R1
  Rule: Recover incomplete work at startup

    @IT-91R1S1
    Scenario: Resume an interrupted publication from committed evidence
      Given SQLite contains one committed issuance of 500 credits and one debit of 1 credit
      And GraphDB contains the issuance and only the identity of the debit
      When UAD starts with GraphDB available
      Then both events have complete RDF evidence under their original identities
      And the authorized operator sees two synchronized events and none pending
      And the available balance remains 499 credits

    @IT-91R1S2
    Scenario: Start while GraphDB remains unavailable
      Given a committed financial event has pending evidence
      When UAD starts while GraphDB is offline
      Then the financial commit remains intact
      And the event remains discoverable for retry
      And the operator sees incomplete synchronization

    @IT-91R1S3
    Scenario: Find a correction interrupted before audit completion
      Given a correction changed a relationship but its audit record is incomplete
      When UAD starts
      Then recovery identifies the incomplete correction and its original evidence
      And the account cannot be reported current until correction and audit evidence agree
      And recovery does not authorize a new correction

  @IT-91R2
  Rule: Publish committed financial changes during normal operation

    @IT-91R2S1
    Scenario Outline: Publish after the authoritative transaction commits
      Given a <change> is being recorded
      When the SQLite transaction commits
      Then synchronization attempts publication using the committed event identity
      And synchronization is confirmed only after verifying the expected relationships and quantities
      And repeating publication creates no duplicate logical event or financial effect

      Examples:
        | change                      |
        | purchased credit issuance   |
        | complimentary grant         |
        | credit consumption          |
        | refund hold                 |
        | refund completion           |
        | credit restoration          |
        | dispute hold                |
        | dispute resolution          |
        | merchant payout reconciliation |

    @IT-91R2S2
    Scenario: Exclude rolled-back operations
      When a financial transaction rolls back before commit
      Then no financial provenance for that transaction is published or queued for retry

    @IT-91R2S3
    Scenario: Lose GraphDB connectivity after commit
      Given a payment has committed and issued credits in SQLite
      When GraphDB becomes unavailable during publication
      Then the result distinguishes the committed payment from pending provenance
      And the next retry uses SQLite without repeating payment capture or issuance

    @IT-91R2S4
    Scenario: Coordinate overlapping workers
      Given two UAD instances discover the same pending event
      When both attempt recovery concurrently
      Then the instances coordinate through durable work records
      And only one logical representation is confirmed
      And an interrupted worker cannot permanently prevent another worker from resuming

  @IT-91R3
  Rule: Reconcile changed accounts every 15 minutes and all accounts nightly

    @IT-91R3S1
    Scenario: Run consecutive 15-minute passes
      Given a scheduled pass finished at 10:00 UTC
      And account A changes at 10:04 UTC
      And account B has older pending evidence
      When the clock reaches 10:15 UTC
      Then the scheduled pass reconciles account A and retries account B
      And unresolved work remains eligible at 10:30 UTC

    @IT-91R3S2
    Scenario: Keep changes made during a pass
      Given a 15-minute pass has selected its work
      When another account changes after that selection
      Then the change remains eligible for reconciliation by the next 15-minute pass

    @IT-91R3S3
    Scenario: Perform a full reconciliation once nightly
      Given the nightly start time and time zone are configured
      And an unchanged account has offsetting RDF events absent from SQLite
      When the configured nightly time arrives
      Then the nightly pass checks every account including accounts without recent activity
      And it identifies both unmatched events despite the matching balance
      And a simultaneous 15-minute pass cannot duplicate financial effects

    @IT-91R3S4
    Scenario: Preserve discrepancies for authorized review
      Given an account has conflicting credit quantities and an incorrect purchase link
      When scheduled reconciliation runs
      Then the authorized operator can inspect both findings and evidence freshness
      And neither conflict is silently overwritten or reported as synchronized
      And no balancing transaction is created

    @IT-91R3S5
    Scenario: Request immediate reconciliation
      Given the next scheduled pass has not yet started
      When an authorized operator requests reconciliation for one account
      Then that account is checked immediately without changing the scheduled cadence
      And the result excludes other accounts' protected information

  @IT-91R4
  Rule: Preserve recovery information across graceful and unexpected shutdown

    @IT-91R4S1
    Scenario: Bound graceful shutdown during an outage
      Given publication is pending and GraphDB is offline
      When UAD receives a graceful shutdown request
      Then UAD attempts to finish pending work within its configured shutdown limit
      And UAD exits without waiting beyond that limit
      And outstanding work remains discoverable at the next startup

    @IT-91R4S2
    Scenario: Terminate immediately after SQLite commits
      Given a credit issuance commits before its RDF publication starts
      When the process terminates without running shutdown handlers
      And UAD restarts with GraphDB available
      Then recovery reconstructs the missing evidence from the committed issuance
      And no additional payment or entitlement is created
