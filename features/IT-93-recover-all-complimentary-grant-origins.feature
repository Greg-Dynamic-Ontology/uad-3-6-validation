@IT-93
Feature: Recover every committed complimentary grant origin
  # Extends IT-84R1S2 and IT-79 without changing previously committed terms.
  Background:
    Given an authorized operator and an empty isolated RDF destination

  @IT-93R1
  Rule: Use evidence appropriate to the original onboarding route

    @IT-93R1S1
    Scenario: Recover an invitation grant after restart
      Given an activated invitation granted 7 credits with no customer signup grant row
      And one of those credits was consumed
      When I recover the account twice after restarting UAD
      Then exactly one grant of 7 links to the original invitation activation and lot
      And exactly one debit of 1 links to that grant
      And the reconciled available balance is 6
      And neither recovery changes SQLite financial history or creates a payment
      And RDF contains no invitation secret, email address or license number

    @IT-93R1S2
    Scenario: Recover a historical signup without a license grant
      Given an original signup grant matches the account, user, onboarding reference, lot and quantity
      And the historical records contain no license grant or offer version
      When I synchronize the grant and reconcile the account
      Then the grant is traceable to the original signup exactly once
      And no license, offer version or expiration is invented
      And current offer terms do not change the historical balance

    @IT-93R1S3
    Scenario: Reject inconsistent invitation evidence without abandoning later events
      Given an invitation activation names a different account from its grant
      And a later independent purchase is valid
      When I recover the grant owner's account
      Then the grant is reported as unresolved with its event identity
      And no cross-account relationship is published
      And the independent purchase is synchronized exactly once
      And neither account balance changes

    @IT-93R1S4
    Scenario: Keep verified signup evidence distinct
      Given a license-based signup grant references an original offer version
      When that grant's license evidence is inconsistent
      Then recovery reports a conflict without falling back to historical signup rules
      And no unverified grant is published
