@IS-1
Feature: Govern regression test authentication

  Rule: Minimize manual authentication during
        regression testing

    Scenario: Reuse authenticated state across
              UI regression tests

      Given the non-UI regression tests have passed
      And the test credits have been loaded
      And the test user has authenticated through WorkOS
      When the UI regression tests are executed
      Then tests requiring an authenticated user
           shall reuse the established authentication state
      And each test shall retain browser context isolation
      And no additional manual authentication shall
           be required while the session remains valid
      And temporary authentication state shall be
           discarded after regression testing