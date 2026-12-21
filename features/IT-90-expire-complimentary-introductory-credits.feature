@IT-90
Feature: Expire complimentary introductory credits after 90 days
  As an appraiser I want to know when my unused introductory credits expire
  so I can plan my validations.

  # Extends IT-80R3S3. The grant time is the original SQLite issuance time.
  # Sample quantities are test data. Eligibility and consumption order are unchanged.
  @IT-90R1
  Rule: Each new complimentary introductory grant has its own 90-day validity period

    @IT-90R1S1
    Scenario: Calculate a separate deadline for each grant under the same offer
      Given two eligible appraisers receive the same introductory offer
      When their grants are issued at the following UTC instants
        | appraiser | granted_at           |
        | A         | 2028-01-01T12:00:00Z |
        | B         | 2028-01-11T12:00:00Z |
      Then the original grant records contain these exclusive UTC deadlines
        | appraiser | expires_at           |
        | A         | 2028-03-31T12:00:00Z |
        | B         | 2028-04-10T12:00:00Z |

    @IT-90R1S2
    Scenario Outline: Enforce the deadline for a new paid validation
      Given the only available funding is one unused introductory credit granted at 2028-01-01T12:00:00Z
      When the appraiser requests a paid validation at <instant>
      Then the introductory credit is <result>
      And the number of credits consumed is <debits>

      Examples:
        | instant                     | result      | debits |
        | 2028-03-31T11:59:59.999999Z | accepted    | 1      |
        | 2028-03-31T12:00:00Z        | unavailable | 0      |
        | 2028-03-31T12:00:01Z        | unavailable | 0      |

    @IT-90R1S3
    Scenario: Expire only the unused introductory balance
      Given 2 of 7 introductory credits have been consumed
      And the account has 10 available purchased credits
      When the introductory grant reaches its deadline
      Then 5 introductory credits are expired and 10 purchased credits remain available
      And history preserves the original grant, deadline and both consumptions
      And no payment, refund or additional consumption is created

    @IT-90R1S4
    Scenario: Replaying onboarding cannot extend the deadline
      Given an introductory grant was issued under the 90-day policy
      When the same onboarding event is retried 30 days later
      Then the original grant and deadline are unchanged
      And no additional grant is issued

    @IT-90R1S5
    Scenario: Preserve previously committed grant terms
      Given earlier grants with fixed deadlines or no expiration
      When the 90-day policy takes effect for new grants
      Then each earlier grant retains its original expiration terms

  @IT-90R2
  Rule: Purchased credits never expire

    @IT-90R2S1
    Scenario: Time alone cannot reduce purchased credits
      Given 10 unused purchased credits and no holds, refunds or reversals
      When 10 years have elapsed since purchase
      Then all 10 purchased credits remain available for validation
      And no expiration event is recorded for the purchase
