# Startup dependency gate; this feature does not provision GraphDB repositories.
# Availability means the configured GraphDB service responds successfully to
# its read-only repository-list request using the application's configured access.
# A successful check does not prove repository-specific permissions, required
# shapes, data correctness, or that a later regression run will pass.
#
# The gate belongs to application startup, so every supported launcher observes
# it. It does not automatically start GraphDB, change its configuration, or
# create/delete repositories. Ongoing runtime outage handling is outside scope.
#
# Live QA (LQAS):
# Use a dedicated development instance. Record the startup outcome, sanitized
# endpoint, elapsed time and diagnostic category. Do not stop a shared service
# or expose credentials. Restore availability after an unavailable-service case.

@IT-76
Feature: Verify GraphDB availability before UAD completes startup
  As a UAD operator
  I want startup to verify access to the configured GraphDB service
  So that UAD does not report readiness while its required graph service is unavailable

  Background:
    Given GraphDB is a required dependency of the UAD application
    And startup uses the GraphDB endpoint and access configuration for the selected environment
    And the GraphDB startup check has a positive finite timeout and a bounded attempt limit

  @IT-76R1
  Rule: UAD completes startup only after GraphDB availability is verified

    @IT-76R1S1 @LQAS
    Scenario: Complete startup when the configured GraphDB service is available
      Given the configured GraphDB service accepts the application's read-only repository-list request
      And it returns HTTP 200 with a valid repository-list response
      When UAD starts
      Then UAD verifies GraphDB availability before reporting application readiness
      And startup continues through its remaining checks
      And the successful GraphDB check is recorded
      And success of this check alone does not bypass any other startup requirement

    @IT-76R1S2 @LQAS
    Scenario Outline: Fail startup when GraphDB availability cannot be verified
      Given the configured GraphDB check encounters <condition>
      When UAD starts
      Then UAD fails startup within the configured time and attempt bounds
      And UAD does not report itself ready or accept normal application work
      And the startup process returns a nonzero exit status
      And the operator receives the diagnostic category <category>
      And the diagnostic identifies the configured endpoint without exposing credentials

      Examples:
        | condition                                      | category              |
        | the connection is refused                      | connection failed     |
        | the service does not respond before the timeout| timeout               |
        | the service returns HTTP 401                    | authentication failed |
        | the service returns HTTP 403                    | access denied         |
        | the service returns HTTP 503                    | service unavailable   |
        | HTTP 200 contains an invalid repository list    | unexpected response   |

    @IT-76R1S3
    Scenario: Reject invalid startup-check configuration
      Given the GraphDB endpoint or startup-check bounds are missing or invalid
      When UAD starts
      Then startup fails with an actionable configuration diagnostic
      And UAD does not silently check a different GraphDB service
      And UAD does not report itself ready

    @IT-76R1S4
    Scenario: Apply the same availability gate through every supported startup entry point
      Given the configured GraphDB service is unavailable
      When UAD is started through any supported application startup entry point
      Then the application performs the GraphDB availability check
      And startup cannot bypass the gate by omitting a particular launcher

  @IT-76R2
  Rule: Startup verification is read-only and recovery requires a fresh check

    @IT-76R2S1
    Scenario: Check availability without changing GraphDB data or configuration
      Given the configured GraphDB service is available
      When UAD performs its startup availability check
      Then the check performs only read-only requests
      And it does not create, update, clear, or delete any repository
      And it does not change data, shapes, permissions, or server configuration
      And it does not require repository creation or deletion privileges


    @LQAS
    @IT-76R2S2
    Scenario: Start successfully after GraphDB availability is restored
      Given an earlier UAD startup failed because GraphDB was unavailable
      And the operator has restored the configured GraphDB service
      When the operator starts UAD again
      Then UAD performs a fresh availability check
      And a successful check allows startup to continue
      And neither the earlier failure nor an earlier success substitutes for the fresh result