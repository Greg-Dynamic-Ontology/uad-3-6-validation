# Startup dependency gate. Availability is verified by a successful read-only
# request to the configured GraphDB repository-list endpoint with a valid
# response. It does not establish repository-specific readiness or data validity.
#
# Interactive startup offers recovery choices. Noninteractive startup fails
# promptly with an actionable diagnostic instead of waiting for operator input.
# Every supported application entry point must enforce the readiness gate.
#
# UAD may launch GraphDB only through an explicitly configured local startup
# command, after the operator selects that option. Endpoint configuration alone
# does not authorize starting a process or provisioning a server.
#
# Live QA (LQAS): use a dedicated development instance. Record the choice,
# sanitized endpoint, diagnostic category and final startup outcome. Do not stop
# shared services, disclose secrets, or alter persistent repositories.

@IT-76
Feature: Verify GraphDB availability and offer recovery during UAD startup
  As a UAD operator
  I want to verify GraphDB availability and choose how to recover when it is unavailable
  So that I can start UAD without accepting work before its required graph service is available

  Background:
    Given GraphDB is a required dependency of UAD
    And startup uses the GraphDB endpoint and access configuration for the selected environment
    And each availability check has a positive finite timeout and a bounded attempt limit

  @IT-76R1
  Rule: UAD reports readiness only after GraphDB availability is verified

    @IT-76R1S1 @LQAS
    Scenario: Continue startup when GraphDB is already available
      Given the configured GraphDB service returns HTTP 200 with a valid repository-list response
      When UAD starts
      Then UAD records a successful GraphDB availability check
      And startup continues through its remaining checks without a GraphDB recovery prompt
      And UAD does not start another GraphDB process
      And success of this check does not bypass any other startup requirement

    @IT-76R1S2 @LQAS
    Scenario: Offer recovery choices when the GraphDB check fails
      Given UAD is starting interactively
      When GraphDB availability cannot be verified within the configured check bounds
      Then UAD does not report readiness or accept normal application work
      And it displays an actionable diagnostic and the configured endpoint without secrets
      And it offers these choices:
        | choice | action                  |
        | 1      | Start GraphDB manually  |
        | 2      | Have UAD start GraphDB  |
        | 3      | Abort UAD startup       |
      And no choice is selected automatically
      And invalid input redisplays the choices without starting a process

    @IT-76R1S3
    Scenario Outline: Explain why the availability check failed
      Given the configured GraphDB check encounters <condition>
      When UAD reports the failed check
      Then the diagnostic identifies <category>
      And it does not expose passwords, tokens, or credentials embedded in URLs
      And an authentication or access failure is not described as proof that GraphDB is stopped

      Examples:
        | condition                                       | category              |
        | connection refused                              | connection failed     |
        | no response before the timeout                  | timeout               |
        | HTTP 401                                        | authentication failed |
        | HTTP 403                                        | access denied         |
        | HTTP 503                                        | service unavailable   |
        | HTTP 200 with an invalid repository-list response| unexpected response   |

  @IT-76R2
  Rule: The operator controls GraphDB startup recovery

    @IT-76R2S1 @LQAS
    Scenario: Let the operator start GraphDB manually
      Given UAD has displayed the GraphDB recovery choices
      When the operator selects "Start GraphDB manually"
      Then UAD explains that the operator must start the configured GraphDB service
      And UAD waits for the operator to request another check or return to the recovery choices
      And UAD does not start GraphDB itself
      When the operator requests another check
      Then UAD performs a fresh bounded availability check
      And success allows UAD startup to continue
      And failure displays the diagnostic and offers the recovery choices again

    @IT-76R2S2 @LQAS
    Scenario: Start the configured local GraphDB instance through UAD
      Given UAD has displayed the GraphDB recovery choices
      And the configured endpoint belongs to a local GraphDB instance
      And an explicit GraphDB startup command is configured for that instance
      And the failure is consistent with an unavailable service
      When the operator selects "Have UAD start GraphDB"
      Then UAD performs a fresh availability check before launching a process
      And if GraphDB is already available UAD continues startup without launching it
      And otherwise UAD invokes the configured startup command once
      And UAD checks availability within a finite startup-wait period
      And only a successful availability check allows UAD startup to continue
      And successful process creation alone is not treated as GraphDB readiness

    @IT-76R2S3
    Scenario Outline: Explain why automatic GraphDB startup cannot proceed
      Given UAD has displayed the GraphDB recovery choices
      And <condition>
      When the operator selects "Have UAD start GraphDB"
      Then UAD explains why automatic startup cannot proceed
      And it does not guess a command, launch another instance, or request elevated privileges
      And it offers manual recovery or abort

      Examples:
        | condition                                             |
        | the configured GraphDB endpoint is remote             |
        | no local GraphDB startup command is configured         |
        | the configured startup command is invalid              |
        | the failure is authentication or access denial         |
        | the endpoint returned an unexpected response           |

    @IT-76R2S4 @LQAS
    Scenario: Recover when an attempted GraphDB launch fails
      Given the operator has requested that UAD start GraphDB
      When the launch fails or GraphDB remains unavailable beyond the startup-wait period
      Then UAD displays the launch or availability failure without exposing secrets
      And UAD does not report readiness
      And UAD offers the three recovery choices again
      And UAD does not automatically repeat the launch
      And any new launch request first checks whether GraphDB has become available

    @IT-76R2S5 @LQAS
    Scenario: Abort UAD startup
      Given UAD is waiting for a GraphDB recovery decision
      When the operator selects "Abort UAD startup"
      Then UAD ends startup with a nonzero exit status
      And UAD does not report readiness or accept normal application work
      And UAD does not stop an existing GraphDB process
      And UAD does not stop a GraphDB process launched during an earlier recovery attempt
      And UAD does not change repositories or their contents

  @IT-76R3
  Rule: All startup paths enforce the dependency gate without destructive side effects

    @IT-76R3S1
    Scenario: Fail noninteractive startup instead of waiting for input
      Given UAD starts without an interactive operator-input channel
      When GraphDB availability cannot be verified
      Then UAD fails startup within the configured check bounds
      And it returns a nonzero exit status with an actionable diagnostic
      And it does not wait for input or automatically start GraphDB

    @IT-76R3S2
    Scenario: Enforce availability across supported startup entry points
      Given the configured GraphDB service is unavailable
      When UAD starts through any supported application startup entry point
      Then that entry point cannot bypass the GraphDB readiness gate
      And interactive startup offers the recovery choices
      And noninteractive startup fails with a diagnostic

    @IT-76R3S3
    Scenario: Preserve GraphDB data during startup checks and recovery
      When UAD checks GraphDB availability or performs operator-selected startup recovery
      Then availability probes make only read-only requests
      And UAD does not create, update, clear, or delete repositories
      And UAD does not change data, shapes, permissions, or server configuration

    @IT-76R3S4
    Scenario: Reject invalid availability-check configuration
      Given the GraphDB endpoint or availability-check bounds are missing or invalid
      When UAD starts
      Then UAD explains the configuration problem
      And it does not silently use another endpoint or unbounded timeout
      And it does not launch GraphDB or report readiness
      And startup ends with a nonzero exit status