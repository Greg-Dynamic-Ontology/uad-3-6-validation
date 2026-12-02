# Integration requirements for existing report-validation lifecycle behavior.
# IT-25 remains authoritative for cycle identity, submissions, transitions,
# history, billable-service facts, and the customer/GSE service boundary.
# IT-2 governs authentication and local user linkage; IT-44 governs customer
# accounts, membership, authorization, and operating-mode policy.
# IT-45 governs credit policy; this feature connects the existing credit
# capability without introducing payment-provider or purchasing workflows.
# IT-46 governs validation coverage and upload-to-report behavior. A corrected
# upload creates a new validation run while retaining its existing open cycle.
# These integration scenarios supplement rather than replace existing tests.
# Integration evidence uses the running application, real HTTP requests,
# configured durable repositories, and the production validation engine.
# Browser scenarios use browser actions, not direct lifecycle service calls.
# Controlled infrastructure failures may be injected at the tested boundary;
# successful validation and persistence are not replaced with canned results.

@IT-66
Feature: Integrate account-authorized report validation
  As an authenticated UAD customer
  I want the browser and API to manage report validation through durable account-owned cycles
  So that my submissions, corrections, results, and history remain consistent and retrievable

  Background:
    Given the UAD application is running at its configured HTTP address
    And the existing sign-in and local-user linkage capability is available
    And customer accounts, memberships, and permissions are governed by IT-44
    And the application connects its API to the existing IT-25 lifecycle services
    And configured durable storage retains cycles, submissions, attempts, results, and history
    And source artifacts are retained or referenced according to the configured retention policy
    And the production validation engine has an identified governed schema and selected constraint-set coverage
    And required new-cycle authorization is supplied by the existing authorization and credit capabilities

  @IT-66BR2
  Rule: A new report request connects account authorization, lifecycle creation, and actual validation

    # Integrates IT-25R2, IT-25R3S1, IT-25R4, IT-25R5S1/S2, and IT-46.
    @IT-66BR2S1
    Scenario: Submit a report and inspect its first actionable result through the browser
      Given a signed-in customer is authorized to open a new validation cycle
      And a controlled ingestible report produces a known governed validation finding
      When the customer uploads the report and requests a new cycle in the browser
      Then the browser submits the request to the running application API
      And one pending account-owned cycle is recorded by the lifecycle services
      And an accepted submission records its own identity, acceptance time, and artifact digest
      And a validation attempt executes the production validation engine against that submission
      And the first actionable result identifies the cycle, submission, attempt, and validation run
      And the cycle transitions to open
      And the browser displays the expected governed finding and affected XML context
      And the result identifies the governed schema and constraint-set versions used
      And the billable-service lifecycle fact is available to credit management
      And the uploaded report remains unchanged

    @IT-66R2S2
    Scenario: Close a new cycle when the first actionable result passes
      Given a signed-in customer is authorized to open a new validation cycle
      And a controlled report passes the selected governed validation coverage
      When the customer submits the report as a new cycle through the API
      Then the production engine evaluates the accepted submission
      And the lifecycle records the passing result for that exact submission
      And the pending cycle transitions directly to passed and closed
      And the browser can retrieve and display the passing result
      And the result states the coverage actually evaluated
      And the billable-service lifecycle fact is available to credit management

    @IT-66R2S3
    Scenario: Reuse a cycle when a new-cycle request is retried
      Given a customer's new-cycle request has been accepted with an idempotency key
      When the customer repeats the same request with the same account-scoped key
      Then the API returns the original cycle identity and its recorded request outcome
      And no duplicate cycle, submission, or validation attempt is created
      And new-cycle authorization and billable-service recording are not repeated

