@IT-99
Feature: Establish production and QA hosting environments for UAD on Railway
  As a release owner
  I want customers and testers to reach independently configured deployments
  So that QA exercises cannot affect production accounts, reports or funds

  # Railway is the approved application host. Stripe provides payments.
  # IT-100 uses a separate Railway worker to exercise only the QA deployment.
  # IT-97 governs grants. IT-98 governs Stripe processing and separate live evidence.
  # Exercise public URLs through isolated routing fixtures in automated tests.
  # Never contact live payment services, modify DNS or deploy from regression.
  # Both paths share a browser origin. Path prefixes are routing, not a trust boundary.

  Background:
    Given Railway hosts separate UAD production and QA services
    And the approved UAD deployment map
      | environment | public base URL                    | WorkOS     | Stripe  |
      | production  | https://dynamicontology.com/uad    | production | live    |
      | QA          | https://dynamicontology.com/uad-qa | staging    | sandbox |

  @IT-99R1
  Rule: Serve each application at its own HTTPS base path

    @IT-99R1S1
    Scenario Outline: Route by complete path segment
      When a browser opens <url> and follows canonical redirects
      Then the final response is from <environment> over HTTPS with a valid certificate for dynamicontology.com
      And the path stays within the assigned base without a redirect loop

      Examples:
        | url                                  | environment |
        | https://dynamicontology.com/uad      | production  |
        | https://dynamicontology.com/uad/     | production  |
        | https://dynamicontology.com/uad-qa   | QA          |
        | https://dynamicontology.com/uad-qa/  | QA          |

    @IT-99R1S2
    Scenario Outline: Keep application navigation under the correct base
      Given an authorized user opens <base> in a browser
      When the user follows links, refreshes a deep link and submits a form
      Then UAD links, static assets, API requests and form actions include <base> exactly once
      And no application request falls through to the other deployment or site root

      Examples:
        | base    |
        | /uad    |
        | /uad-qa |

    @IT-99R1S3
    Scenario: Upgrade insecure navigation before authentication
      When a visitor requests either application landing page over HTTP
      Then navigation redirects to the corresponding HTTPS address before sign-in
      And no session cookie or protected content is served over HTTP

    @IT-99R1S4
    Scenario: Protect unrelated website routes
      When requests arrive for /, /uad-other and /uad-qa-preview
      Then neither UAD deployment handles those requests
      And the existing website retains its own routing

    @IT-99R1S5
    Scenario: Verify public routing to the intended Railway service
      Given the approved domain routes both base paths through the configured HTTPS entry point
      When the release reviewer compares public responses with the Railway deployment inventory
      Then /uad reaches the production UAD service and /uad-qa reaches the QA UAD service
      And the routing layer preserves the external base path for generated URLs
      And an unavailable QA service cannot fall back to production or the reverse
      And alternate service addresses cannot bypass access controls

  @IT-99R2
  Rule: Keep authoritative SQLite data and derived GraphDB repositories separate

    @IT-99R2S1
    Scenario: Verify distinct persistent stores
      Given both deployments are configured
      When their resolved storage targets are compared
      Then the SQLite databases reside on distinct persistent storage targets
      And each deployment has a distinct GraphDB repository
      And each runtime can read and write only its own stores

    @IT-99R2S2
    Scenario Outline: Stop before opening an unsafe data target
      Given a deployment resolves to <unsafe target>
      When startup validates the environment bindings
      Then readiness fails before migrations, application writes or scheduled jobs
      And diagnostics identify the affected component without revealing credentials

      Examples:
        | unsafe target                                  |
        | the other deployment's SQLite file via an alias |
        | the other deployment's GraphDB repository       |
        | a missing database configuration                |
        | an unrecognized environment identifier          |

    @IT-99R2S3
    Scenario: Separate records even when identifiers coincide
      Given both isolated stores contain matching fixture account and report IDs
      When QA records a synthetic validation and debit and runs RDF synchronization
      Then only QA SQLite and its derived repository reflect that activity
      And the production fixture balances, reports and RDF remain unchanged
      And a QA restart preserves the committed QA records

    @IT-99R2S4
    Scenario: Restrict QA data to synthetic fixtures
      When a QA refresh requests a production database, report archive or repository backup
      Then the refresh is refused before importing customer data
      And the approved synthetic dataset remains available

    @IT-99R2S5
    Scenario Outline: Persist each Railway environment independently
      Given <environment> has its own Railway volume for SQLite and a private GraphDB container with its own persistent data
      When the application and GraphDB services are redeployed
      Then the original <environment> SQLite ledger and GraphDB repository remain available
      And neither store is mounted by the other environment or the IT-100 worker
      And neither database is exposed directly to the public internet

      Examples:
        | environment |
        | production  |
        | QA          |

  @IT-99R3
  Rule: Bind WorkOS authentication and sign-out to the originating deployment

    @IT-99R3S1
    Scenario Outline: Complete sign-in with the registered callback
      Given a user authorized for <environment> starts sign-in
      When UAD creates the WorkOS authorization request
      Then it uses the <client> WorkOS client and the exact redirect URI <callback>
      When the matching callback completes with valid single-use state
      Then the user returns to the original authorized page within <environment>

      Examples:
        | environment | client     | callback                                           |
        | production  | production | https://dynamicontology.com/uad/auth/callback      |
        | QA          | staging    | https://dynamicontology.com/uad-qa/auth/callback   |

    @IT-99R3S2
    Scenario Outline: Reject an invalid authentication context
      When the receiving deployment processes <invalid input>
      Then it creates no authenticated session or customer membership
      And it does not redirect to an unapproved destination

      Examples:
        | invalid input                              |
        | a staging authorization response in production |
        | a production authorization response in QA  |
        | state issued by the other deployment       |
        | previously consumed state                  |
        | a return URL outside the originating base  |

    @IT-99R3S3
    Scenario Outline: End only the intended session
      Given an authorized tester has separate sessions in both deployments
      When the tester signs out of <environment>
      Then the corresponding UAD and WorkOS sessions end
      And the signed-out return page is under <base>
      And replaying the ended session cannot reopen a protected page
      And the other deployment's session remains unchanged

      Examples:
        | environment | base    |
        | production  | /uad    |
        | QA          | /uad-qa |

  @IT-99R4
  Rule: Keep Stripe checkout, redirects and notifications in one environment

    @IT-99R4S1
    Scenario Outline: Generate checkout destinations from trusted configuration
      Given an authorized billing user and an enabled <environment> checkout fixture
      When the user starts a purchase with an untrusted forwarded host header
      Then the provider request uses only the configured <mode> merchant and prices
      And success and cancellation URLs resolve under <base> on the approved host
      And neither return URL alone issues credits

      Examples:
        | environment | mode    | base                               |
        | production  | live    | https://dynamicontology.com/uad    |
        | QA          | sandbox | https://dynamicontology.com/uad-qa |

    @IT-99R4S2
    Scenario Outline: Deliver signed events directly to the intended listener
      Given a matching unpaid order in <environment>
      When a simulated paid event in <mode> mode is posted to <endpoint>
      Then the original signed body reaches only the <environment> listener without redirection
      And the listener verifies its own endpoint secret, mode, merchant and order
      And fulfillment affects only that environment under IT-98

      Examples:
        | environment | mode    | endpoint                                                 |
        | production  | live    | https://dynamicontology.com/uad/payment-notifications    |
        | QA          | sandbox | https://dynamicontology.com/uad-qa/payment-notifications |

    @IT-99R4S3
    Scenario Outline: Refuse cross-environment notification delivery
      When a notification signed for <source> is submitted to <target>
      Then the receiving endpoint rejects the notification
      And neither environment records a payment, refund or credit change

      Examples:
        | source     | target     |
        | production | QA         |
        | QA         | production |

    @IT-99R4S4
    Scenario: Prevent real charges from QA
      Given QA is supplied a live Stripe key or production price binding
      When checkout configuration is validated
      Then QA payment readiness fails before any live provider request
      And no production configuration is used as a fallback

  @IT-99R5
  Rule: Enforce environment access independently of URL paths and persona labels

    @IT-99R5S1
    Scenario Outline: Restrict protected QA access to explicitly authorized staff
      Given an authenticated <actor>
      When the actor requests the QA workspace through the browser and its API
      Then both requests are <decision> under IT-97
      And no permissions are created in production

      Examples:
        | actor                                  | decision |
        | QA staff member with a QA grant        | allowed  |
        | developer with a QA grant              | allowed  |
        | developer without a QA grant           | denied   |
        | customer with production access only   | denied   |

    @IT-99R5S2
    Scenario Outline: Reject a credential issued for another environment
      Given the same user identifier exists in both deployments
      When a protected request to <target> carries only a session issued by <source>
      Then the server denies access before returning data or changing records
      And no local session is created from the foreign session

      Examples:
        | source     | target     |
        | QA         | production |
        | production | QA         |

    @IT-99R5S3
    Scenario: Protect sessions on the shared browser origin
      Given a browser signs in to each deployment
      When the reviewer inspects session configuration and browser storage
      Then session cookies have distinct names, matching base paths, Secure and HttpOnly flags
      And each deployment validates its own session keys and environment binding
      And no credentials or protected records are stored in shared browser storage or shared caches
      And protected responses prohibit caching

    @IT-99R5S4
    Scenario: Keep server secrets and job permissions local
      When a QA runtime or scheduled service requests production credentials or recovery access
      Then access is denied and the attempted operation is recorded without secret values
      And no production job runs on behalf of QA
      And no secret is returned to the browser or written into logs or RDF

    @IT-99R5S5
    Scenario: Review the residual same-origin risk before release
      Given the two deployments share the same scheme, host and port
      When the release owner reviews browser isolation
      Then the review identifies that scripts on either path share the browser origin
      And cookie paths alone cannot satisfy the isolation review
      And release is blocked if QA code is not trusted to production standards

  @IT-99R6
  Rule: Make QA unmistakable to users

    @IT-99R6S1
    Scenario Outline: Keep a visible and accessible QA label
      When a user opens or refreshes the QA <page> on desktop or mobile
      Then the page title and a persistent text banner identify QA
      And the banner states that data is synthetic and payments are simulated
      And the distinction remains understandable without color

      Examples:
        | page                     |
        | UAD sign-in entry        |
        | account dashboard        |
        | validation results       |
        | checkout confirmation    |
        | checkout return page     |
        | UAD error page           |

    @IT-99R6S2
    Scenario: Warn before leaving UAD for sandbox checkout
      When an authorized tester reviews a QA credit purchase
      Then the final UAD action identifies sandbox checkout before redirect
      And the return page identifies the transaction as simulated

    @IT-99R6S3
    Scenario: Keep QA messaging out of production
      When a production customer opens the dashboard and purchase confirmation
      Then neither page displays a QA label or synthetic balance
      And neither page links to the QA checkout flow

  @IT-99R7
  Rule: Deploy, back up and roll back each environment independently

    @IT-99R7S1
    Scenario: Promote a reviewed build without copying QA state
      Given an identified build passed QA and its production deployment is approved
      When the release operator promotes that build
      Then production uses the reviewed artifact with production configuration
      And no QA data, credentials, sessions or queued jobs are copied
      And the deployment records the actor, target, build, previous version and time

    @IT-99R7S2
    Scenario: Require a recoverable backup before a data migration
      Given a release requires a schema change
      When the operator prepares the target environment for migration
      Then a consistent protected SQLite backup is identified by environment and revision
      And isolated restore verification checks account, ledger and pending publication integrity
      And migration cannot proceed if backup or verification fails

    @IT-99R7S3
    Scenario: Roll back an unhealthy deployment without erasing transactions
      Given a release fails health checks after a payment has committed
      When the authorized operator stops new sales and initiates rollback
      Then a compatible previous build is restored without overwriting committed transactions
      And pending notifications and publication work remain recoverable without duplicate grants
      And derived RDF is reconciled from the target SQLite state
      And the other environment is unchanged
      And the rollback and verification results are recorded

    @IT-99R7S4
    Scenario: Stop an unsafe rollback
      Given the previous build cannot read the migrated schema safely
      When rollback is requested
      Then automatic rollback and destructive backup replacement are blocked
      And affected writes remain suspended pending an approved recovery plan
      And operators receive the target, build and failure reason without credentials

    @IT-99R7S5
    Scenario: Deploy the Railway test worker independently
      Given the IT-100 worker has its own persistent campaign storage and QA-only service identity
      When an authorized operator redeploys the worker
      Then neither UAD application service is restarted by that deployment
      And the worker can recover its checkpoints without access to production variables
      And it submits through the protected QA application endpoint

  @IT-99R8
  Rule: Require readiness evidence and two-phase regression before release

    @IT-99R8S1
    Scenario Outline: Check each deployment independently
      Given the release candidate is configured for <environment>
      When the operator runs non-mutating readiness checks
      Then evidence identifies the build, environment, HTTPS base, storage bindings and WorkOS callback
      And it distinguishes core application health from Stripe checkout readiness
      And no real charge, refund, validation debit or live webhook replay occurs

      Examples:
        | environment |
        | QA          |
        | production  |

    @IT-99R8S2
    Scenario: Keep live sales disabled until IT-98 is ready
      Given routing, authentication and storage are healthy
      But production Stripe configuration has not passed IT-98 readiness checks
      When the release owner reviews hosting readiness
      Then the hosting result is recorded separately from payment readiness
      And live checkout remains disabled without blocking authorized report history
      And no live Stripe LQAS success is inferred

    # Review evidence outside pytest. Do not invoke the regression suite from itself.
    @IT-99R8S3
    Scenario: Require both regression phases on the same candidate before commit
      Given focused IT-99 tests passed under the two-phase standard in docs/methodology/otdd-development-flow.md
      When the reviewer inspects regression-phase-1.log, regression-phase-2.log and regression-partition.ttl
      Then run-regression-phase-1.bat finished GREEN before run-regression-phase-2.bat began
      And both phases and the combined run exited with code 0 for the same unchanged candidate and run ID
      And the selections are disjoint and cover every eligible test
      And each eligible test started and finished exactly once in its assigned phase
      And the existing sign-in, authorized validation, unauthorized account denial and sign-out checks passed

    @IT-99R8S4
    Scenario Outline: Reject incomplete regression evidence
      Given the release review identifies <defect>
      When the reviewer evaluates the pre-commit decision
      Then acceptance is blocked and the existing evidence is retained
      And a fresh Phase 1 is required after correction

      Examples:
        | defect                                |
        | an incomplete hosted sign-in          |
        | missing or mismatched run evidence    |
        | a skipped required acceptance case    |
        | an omitted or duplicated eligible test |
        | a candidate change between phases     |
        | a nonzero phase or combined exit code |

    @IT-99R8S5
    Scenario: Verify the Railway deployment inventory before release
      When a release reviewer checks the Railway environment and service bindings
      Then the evidence identifies the application build, routing target, volume and private GraphDB service for each environment
      And the worker is separate from both web services with a QA-only target
      And missing or crossed environment bindings block approval without exposing secret values
