# Makes the validation-stage prerequisite explicit for IT-42, IT-43, and IT-66.
# Adds a feature; does not replace existing feature files.
# Schema PASS means successful validation against the governed XML schema,
# not merely well-formed XML or the presence of VALUATION_ANALYSIS.
# Data validation means downstream data-constraint evaluation, including
# required-data and applicable business-rule checks.
# The gate belongs to the validation service across supported submission paths.
# It does not define credit charging, refund, or customer-cycle lifecycle policy.
#
# Implementation discrepancy observed in saved source on 2026-12-02:
# app/services/validation.py invokes evaluate_required_data when root and
# schema_assessment exist, without requiring schema_assessment.schema_valid.
# Its overall passed flag checks schema validity after evaluation.
# app/services/account_cycle_validation.py uses that service.
# Status: OPEN. Adding this feature neither fixes nor verifies the implementation.
#
# Test evidence must establish that data evaluators were not invoked when
# blocked. An empty findings list alone does not establish non-execution.

@IT-77
Feature: Require schema success before evaluating UAD data constraints
  As a customer submitting a UAD appraisal XML report
  I want data validation to occur only after the report passes its governed schema
  So that data findings are based on a schema-valid report and blocked checks are reported honestly

  Background:
    Given the submission identifies the exact XML content to validate
    And UAD identifies the governed schema version for that submission
    And the selected data constraints are identified for the validation run

  @IT-77R1
  Rule: Only an explicit schema pass permits data validation

    @IT-77R1S1
    Scenario: Evaluate data constraints after schema validation passes
      Given the submitted XML passes validation against the governed schema
      When UAD validates the submission
      Then schema validation completes successfully before any data constraint is evaluated
      And UAD evaluates the selected data constraints according to their applicability
      And the result records schema success and actual data-validation coverage
      And schema success alone does not establish an overall passing result

    @IT-77R1S2
    Scenario: Block data validation for parseable XML that fails the schema
      Given the submitted XML is well formed
      And it contains VALUATION_ANALYSIS in the expected UAD namespace
      But it violates the governed schema
      When UAD validates the submission
      Then the result records schema failure and its findings
      And no data-constraint evaluator is invoked
      And the data-validation stage is recorded as "NOT_RUN_SCHEMA_GATE"
      And the overall validation result is not passing

    @IT-77R1S3
    Scenario: Block data validation for malformed XML
      Given the submitted XML is not well formed
      When UAD validates the submission
      Then the result records the parsing failure
      And no schema pass is recorded
      And no data-constraint evaluator is invoked
      And the data-validation stage is recorded as "NOT_RUN_SCHEMA_GATE"
      And the overall validation result is not passing

    @IT-77R1S4
    Scenario Outline: Block data validation when schema assessment cannot complete
      Given schema assessment encounters <condition>
      When UAD validates the submission
      Then the result records an operational error or incomplete schema assessment
      And that outcome is distinguished from a completed schema rejection
      And no schema pass is recorded
      And no data-constraint evaluator is invoked
      And the data-validation stage is recorded as "NOT_RUN_SCHEMA_GATE"
      And the overall validation result is not passing

      Examples:
        | condition                            |
        | an unavailable schema validator      |
        | an unavailable governed schema       |
        | an interrupted schema assessment     |
        | an incomplete schema assessment      |

  @IT-77R2
  Rule: The schema gate applies to the exact submission through every supported validation path

    @IT-77R2S1
    Scenario: Do not reuse schema success for different XML content
      Given an original XML report has passed schema validation
      And a modified version of that report violates the governed schema
      When the modified report is submitted for validation
      Then schema assessment applies to the modified content
      And the original report's schema pass does not authorize data validation of the modified report
      And no data-constraint evaluator is invoked for the modified report
      And the result identifies the submitted content hash and governed schema identity

    @IT-77R2S2
    Scenario Outline: Enforce the gate through supported customer submission paths
      Given a schema-invalid XML report has been prepared
      And the caller meets the authorization and submission prerequisites for <path>
      When the report is submitted through <path>
      Then the validation service enforces the schema gate
      And no data-constraint evaluator is invoked for that report
      And the result records schema failure and data validation as "NOT_RUN_SCHEMA_GATE"

      Examples:
        | path                                      |
        | the customer-account browser workflow     |
        | the supported report-validation API       |

  @IT-77R3
  Rule: Reports distinguish schema findings from data checks that did not run

    @IT-77R3S1
    Scenario: Report blocked data checks without claiming data coverage
      Given schema validation rejected a submitted report
      When UAD presents or returns the validation result
      Then the result retains the schema findings
      And it explains that data validation did not run because schema validation failed
      And it does not report data constraints as evaluated or passed
      And it does not fabricate data findings for checks that were blocked
      And the recorded data-validation coverage reflects no execution
      And the result identifies the submitted content hash and schema version and hash

    @IT-77R3S2
    Scenario: Evaluate data checks normally after a corrected report passes schema validation
      Given an earlier submission failed schema validation and data validation was blocked
      And a corrected submission passes the governed schema
      When UAD validates the corrected submission
      Then data validation begins only after schema success for the corrected content
      And the corrected submission records its own stage outcomes and data findings
      And the earlier submission's failure and blocked-stage evidence remain unchanged