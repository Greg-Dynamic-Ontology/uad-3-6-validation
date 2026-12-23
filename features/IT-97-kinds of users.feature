@IT-97
Feature: Identify UAD users and scope their responsibilities
  As a UAD account holder
  I want each person to use one identity across authorized responsibilities
  So that customer and staff work stays within its approved boundaries

  # Approved scope: 12 human personas, four existing customer account roles and separate service identities.
  # IT-44 and IT-65 govern customer account permissions. IT-85 governs licensing and rosters.
  # IT-91 and IT-96 govern automated recovery and operator actions.

  @IT-97R1
  Rule: A persona describes work and does not grant permissions

    @IT-97R1S1
    Scenario: Identify the five requested personas by stable codes
      Given the UAD persona catalog is available
      When I list its supported personas
      Then it contains exactly 12 human personas including
        | code                 | responsibility                         |
        | appraiser            | Prepare and validate appraisal reports |
        | developer            | Develop and diagnose UAD software      |
        | qa_staff             | Test UAD software                      |
        | amc_administrator    | Manage an AMC roster and sponsorships  |
        | lender_administrator | Manage a lender roster and sponsorships |

    @IT-97R1S2
    Scenario: Distinguish customer review and billing from internal operations
      Given the UAD persona catalog is available
      When I list its supported personas
      Then it includes these seven additional personas
        | code                  | responsibility                              |
        | appraisal_reviewer    | Review assigned appraisal results           |
        | billing_administrator | Manage customer purchases and invoices      |
        | customer_support      | Investigate customer account issues         |
        | financial_operator    | Reconcile transactions and handle refunds   |
        | validation_operator   | Investigate overdue validation cycles       |
        | access_administrator  | Administer approved access assignments      |
        | auditor               | Inspect authorized audit records read-only  |

    @IT-97R1S3
    Scenario: Preserve existing accounts during migration
      Given existing users have owner, billing administrator, validator or reviewer roles
      When persona support is introduced
      Then existing account memberships and permissions remain unchanged
      And no user is automatically classified as staff or a licensed appraiser
      And no new customer account or introductory credit grant is created

    @IT-97R1S4
    Scenario: Keep automated recovery separate from human staff
      Given a scheduled recovery job runs under a service identity
      When the job records a recovery action
      Then the audit record identifies the service identity
      And the job does not inherit a human operator's permissions

  @IT-97R2
  Rule: Check permissions for the current account, resource and environment on every request

    @IT-97R2S1
    Scenario: One person works in two accounts
      Given one identity is an authorized appraiser in account A and reviewer in account B
      When the person reviews an assigned result in B
      Then the review is allowed
      But submitting a validation in B using the permission from A is denied

    @IT-97R2S2
    Scenario Outline: Limit organization administration to the authorized client
      Given a <persona> has roster management permission only for client A
      And the same appraiser works for clients A and B
      When the administrator requests each client's roster
      Then only the request for A succeeds
      And no reports or billing details from B are disclosed

      Examples:
        | persona              |
        | amc_administrator    |
        | lender_administrator |

    @IT-97R2S3
    Scenario Outline: Deny unapproved actions even by direct API request
      Given a signed-in person has the <persona> persona
      And the person lacks permission for <action> in the target scope
      When the person requests <action> directly
      Then access is denied without disclosing protected data or changing business records

      Examples:
        | persona               | action                              |
        | developer             | read a production report            |
        | qa_staff              | use a test grant in production      |
        | customer_support      | issue a refund                      |
        | billing_administrator | adjust the internal credit ledger   |
        | financial_operator    | restore an overdue validation cycle |
        | validation_operator   | approve a refund                    |
        | auditor               | edit an audit record                |
        | appraiser             | mark a license verified             |
        | appraisal_reviewer    | submit an appraisal                 |

    @IT-97R2S4
    Scenario: Prevent self-escalation
      Given an access administrator can manage other users in an approved scope
      When the administrator attempts to grant themselves additional privileges
      Then the request is denied and audited
      And their effective permissions remain unchanged

    @IT-97R2S5
    Scenario: Require explicit permission for administrative operations
      Given a person has the billing administrator persona in account A
      And the person has no billing permission in A
      When the person requests an invoice for A
      Then access is denied
      When the person receives the billing administrator account role for A and retries
      Then access to that invoice is allowed

    @IT-97R2S6
    Scenario Outline: Roster management alone never unlocks billing or review
      Given a <persona> with only roster and sponsorship permissions for client A
      When the administrator attempts to <activity> for client A
      Then access is denied without disclosing protected data or changing business records

      Examples:
        | persona              | activity                |
        | amc_administrator    | read a report           |
        | amc_administrator    | purchase credits        |
        | lender_administrator | read a report           |
        | lender_administrator | purchase credits        |

  @IT-97R3
  Rule: SQLite holds authoritative assignments and GraphDB represents them as derived RDF

    @IT-97R3S1
    Scenario: Record a scoped assignment atomically
      Given an administrator is authorized to assign a persona in a specific scope
      When the administrator assigns it to an existing identity
      Then SQLite commits the identity reference, persona code, scope and active status
      And the same transaction records the actor, time, change and pending RDF update
      And the assignment alone grants no new account permissions or administrative privileges

    @IT-97R3S2
    Scenario: Roll back an incomplete assignment
      Given recording the assignment audit entry will fail
      When an authorized administrator attempts the assignment
      Then no assignment or pending RDF update is committed
      And no RDF assignment is published

    @IT-97R3S3
    Scenario: Enforce revocation while GraphDB is offline
      Given a signed-in operator has a scoped staff grant requiring an active assignment
      And GraphDB is unavailable
      When an authorized administrator revokes the assignment in SQLite
      Then the operator's next request requiring that assignment is denied
      And the revocation is audited and queued for RDF synchronization
      And unrelated grants remain unchanged

    @IT-97R3S4
    Scenario: Rebuild the derived representation safely
      Given SQLite contains active and revoked assignments
      When synchronization runs twice after GraphDB recovers
      Then RDF represents each current assignment once using stable identity, persona and scope identifiers
      And revoked assignments have no active relationship
      And the projection contains no credentials or session tokens
      And RDF alone cannot authorize a request

  # A sole appraiser is an appraiser with an individual account.
  @IT-97R4
  Rule: A sole appraiser can operate independently within their own account

    @IT-97R4S1
    Scenario: Establish an individual account without an employer or sponsor
      Given a verified appraiser completes individual account setup
      When the account becomes active
      Then the appraiser receives these explicit role grants only for that account
        | role                  |
        | owner                 |
        | billing administrator |
        | validator             |
        | reviewer              |
      And the appraiser persona alone confers none of those grants
      And no AMC or lender membership is required

    @IT-97R4S2
    Scenario Outline: Authorize individual self-service by role
      Given a sole appraiser has all four grants on their active individual account
      When the appraiser requests permission to <activity> on that account
      Then the request is authorized through the <role> grant
      When that grant is revoked and the same permission is requested again
      Then the remaining grants do not authorize that activity

      Examples:
        | role                  | activity                                         |
        | owner                 | request account closure                          |
        | billing administrator | purchase validation credits                      |
        | billing administrator | view balances and credit ledger activity         |
        | billing administrator | view payments, refunds and invoices              |
        | validator             | submit reports and manage validation cycles      |
        | reviewer              | view reports, findings and cycle histories       |

    @IT-97R4S3
    Scenario: Keep independent work private
      Given a sole appraiser is also on an AMC roster and a lender roster
      When the appraiser starts a chargeable validation for no client with sufficient personal credits
      Then only the individual account is charged
      And neither organization can see the report or its findings through roster membership

    @IT-97R4S4
    Scenario: Use only the selected sponsor's credits
      Given a sole appraiser has an active roster membership with a selected client
      And the client has insufficient credits but the individual account has enough
      When the appraiser requests a new chargeable validation for that client
      Then the validation is refused
      And no account is charged

    @IT-97R4S5
    Scenario Outline: Prevent individual account privileges from crossing boundaries
      Given a sole appraiser has all four individual account grants and no other permissions
      When the appraiser attempts to <activity> through the API
      Then access is denied without disclosing protected data or changing business records

      Examples:
        | activity                                     |
        | read another appraiser's report              |
        | view a sponsor's financial ledger            |
        | add themselves to a client roster            |
        | charge a client without active sponsorship   |
        | grant themselves additional credits          |
        | approve or issue a refund                    |
        | override a validation finding                |
        | restore a credit through operator recovery   |
        | grant themselves staff privileges            |

    @IT-97R4S6
    Scenario: Request a refund without approving or executing it
      Given the sole appraiser has billing access and an eligible personal purchase
      When the appraiser requests a refund for that purchase
      Then the request is recorded for authorized financial operations
      And no approval, provider refund or credit restoration occurs from that request alone

    @IT-97R4S7
    Scenario: Enforce the individual account invitation restriction even for an owner
      Given the sole appraiser owns an individual account
      When the owner attempts to invite another person through the API
      Then the invitation is denied and no invitation or membership is created

    @IT-97R4S8
    Scenario: Allow an authorized owner to invite after conversion
      Given the individual account has been converted to a multi-user account
      And the owner retains membership management permission
      When the owner invites an eligible new user
      Then an invitation is issued for that person's own identity
      And the invitation does not grant use of the owner's credentials

    @IT-97R4S9
    Scenario Outline: Block customer transfers even between accounts the appraiser controls
      Given the appraiser controls two accounts and has sufficient <kind> credits
      When the appraiser requests a transfer between those accounts
      Then the transfer is denied and neither balance nor ledger changes

      Examples:
        | kind          |
        | purchased     |
        | complimentary |

    @IT-97R4S10
    Scenario: Require separate sign-ins for each person
      Given an appraiser has signed in with their own identity
      When a second person requests access as a user of the same login
      Then no shared login or delegated session is issued
      And the second person must sign in with a distinct identity and obtain their own grants

    @IT-97R4S11
    Scenario Outline: Allow authorized actions for the appraiser
      Given a signed-in user with the appraiser persona
      And the user has only an individual account with all four roles, a verified license and an active funded client roster membership
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | read personal findings |
        | resubmit a corrected report |
        | start a validation billed only to the selected sponsor |

    @IT-97R4S12
    Scenario Outline: Reject prohibited actions for the appraiser
      Given a signed-in user with the appraiser persona
      And the user has only an individual account with all four roles, a verified license and an active funded client roster membership
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | mark their license verified |
        | claim another introductory grant by joining a roster |
        | edit recorded validation history |
        | charge an ended sponsorship |
        | close the sponsor's account |

  @IT-97R5
  Rule: AMC administrator access stays within the assigned scope

    @IT-97R5S1
    Scenario Outline: Allow authorized actions for the amc administrator
      Given a signed-in user with the amc_administrator persona
      And the user has only roster and sponsorship management, reviewer and billing grants for AMC A only
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | add a verified appraiser to AMC A |
        | end an AMC A membership while preserving its history |
        | sponsor an AMC A order |
        | review an assigned AMC A result |
        | buy credits for AMC A |
        | read an AMC A invoice |

    @IT-97R5S2
    Scenario Outline: Reject prohibited actions for the amc administrator
      Given a signed-in user with the amc_administrator persona
      And the user has only roster and sponsorship management, reviewer and billing grants for AMC A only
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | duplicate an active membership |
        | change a lender roster |
        | charge another client |
        | debit personal credits for an unfunded AMC order |
        | read personal work by a roster member |
        | read another client's result |
        | adjust a ledger entry |
        | issue a refund |

  @IT-97R6
  Rule: Lender administrator access stays within the assigned scope

    @IT-97R6S1
    Scenario Outline: Allow authorized actions for the lender administrator
      Given a signed-in user with the lender_administrator persona
      And the user has only roster and sponsorship management, reviewer and billing grants for lender A only
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | add a verified appraiser to lender A |
        | end a lender A membership |
        | sponsor a lender A order |
        | inspect an assigned lender A validation history |
        | buy lender A credits |
        | view lender A transactions |

    @IT-97R6S2
    Scenario Outline: Reject prohibited actions for the lender administrator
      Given a signed-in user with the lender_administrator persona
      And the user has only roster and sponsorship management, reviewer and billing grants for lender A only
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | add an appraiser to an independent AMC |
        | remove an AMC member |
        | charge another lender |
        | charge an AMC |
        | redirect a lender order to the appraiser |
        | read an AMC report based only on loan financing |
        | read an appraiser's personal balance |
        | change a validation outcome |

  @IT-97R7
  Rule: Appraisal reviewer access stays within the assigned scope

    @IT-97R7S1
    Scenario Outline: Allow authorized actions for the appraisal reviewer
      Given a signed-in user with the appraisal_reviewer persona
      And the user has only reviewer access to report A only
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | read report A |
        | inspect its findings |
        | compare its cycle results |
        | identify issues in its validation history |

    @IT-97R7S2
    Scenario Outline: Reject prohibited actions for the appraisal reviewer
      Given a signed-in user with the appraisal_reviewer persona
      And the user has only reviewer access to report A only
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | read an unassigned report |
        | read another account's report |
        | edit a report |
        | suppress a finding |
        | alter the recorded outcome |
        | submit corrections |
        | open a paid cycle |
        | spend credits |
        | manage rosters |
        | modify membership |
        | change billing |

  @IT-97R8
  Rule: Billing administrator access stays within the assigned scope

    @IT-97R8S1
    Scenario Outline: Allow authorized actions for the billing administrator
      Given a signed-in user with the billing_administrator persona
      And the user has only billing administrator access for account A only
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | buy credits for A |
        | read A's balance |
        | inspect A's ledger |
        | inspect A's purchases |
        | read A's invoices |
        | check A's payments |
        | check A's refund status |
        | trace a charge in A |

    @IT-97R8S2
    Scenario Outline: Reject prohibited actions for the billing administrator
      Given a signed-in user with the billing_administrator persona
      And the user has only billing administrator access for account A only
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | award introductory credits |
        | change expiration rules |
        | rewrite the ledger |
        | inspect another account's finances |
        | approve a refund |
        | issue a refund |
        | mark a provider refund complete |
        | read appraisal contents |
        | change findings |
        | manage users |

  @IT-97R9
  Rule: Developer access stays within the assigned scope

    @IT-97R9S1
    Scenario Outline: Allow authorized actions for the developer
      Given a signed-in user with the developer persona
      And the user has only development access to approved test data and redacted diagnostics
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | run development tests |
        | debug a reproduced defect |
        | read redacted diagnostics |
        | simulate payment failure |
        | simulate validation failure |

    @IT-97R9S2
    Scenario Outline: Reject prohibited actions for the developer
      Given a signed-in user with the developer persona
      And the user has only development access to approved test data and redacted diagnostics
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | read live customer reports |
        | retrieve customer credentials |
        | retrieve session tokens |
        | issue a real refund |
        | edit production balances |
        | grant production access |

  @IT-97R10
  Rule: QA staff access stays within the assigned scope

    @IT-97R10S1
    Scenario Outline: Allow authorized actions for the qa staff
      Given a signed-in user with the qa_staff persona
      And the user has only QA access to prepared identities and test fixtures only
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | run acceptance tests |
        | run regression tests |
        | test role boundaries with fixtures |
        | test sponsored billing with fixtures |
        | record a defect |
        | verify a fix |

    @IT-97R10S2
    Scenario Outline: Reject prohibited actions for the qa staff
      Given a signed-in user with the qa_staff persona
      And the user has only QA access to prepared identities and test fixtures only
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | use a test grant in production |
        | read a live appraisal |
        | spend real customer credits |
        | change live findings |
        | approve a live refund |
        | grant staff access |

  @IT-97R11
  Rule: Customer support access stays within the assigned scope

    @IT-97R11S1
    Scenario Outline: Allow authorized actions for the customer support
      Given a signed-in user with the customer_support persona
      And the user has only support access to case A and its permitted status fields only
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | check account status for A |
        | read onboarding requirements for A |
        | check verification status for A |
        | check transaction status for A |
        | check validation status for A |
        | refer a billing discrepancy to finance |
        | refer an interrupted cycle to validation operations |

    @IT-97R11S2
    Scenario Outline: Reject prohibited actions for the customer support
      Given a signed-in user with the customer_support persona
      And the user has only support access to case A and its permitted status fields only
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | verify a license manually |
        | bypass authentication |
        | read report contents |
        | read unrelated customer records |
        | issue a refund |
        | restore credits |
        | impersonate a customer |
        | elevate privileges |

  @IT-97R12
  Rule: Financial operator access stays within the assigned scope

    @IT-97R12S1
    Scenario Outline: Allow authorized actions for the financial operator
      Given a signed-in user with the financial_operator persona
      And the user has only financial reconciliation, refund approval and provider recovery grants for case A
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | reconcile a purchase |
        | reconcile a credit entry |
        | inspect a provider transaction |
        | approve an eligible refund |
        | initiate an eligible refund with the required credit hold |
        | investigate an uncertain provider response |
        | apply a verified refund result once |
        | review a financial recovery exception |

    @IT-97R12S2
    Scenario Outline: Reject prohibited actions for the financial operator
      Given a signed-in user with the financial_operator persona
      And the user has only financial reconciliation, refund approval and provider recovery grants for case A
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | edit a balance directly |
        | erase financial history |
        | refund ineligible credits |
        | skip a required hold |
        | mark a timeout as definitive failure |
        | duplicate a completed refund |
        | restore a validation cycle |
        | change appraisal findings |
        | grant staff access |

  @IT-97R13
  Rule: Validation operator access stays within the assigned scope

    @IT-97R13S1
    Scenario Outline: Allow authorized actions for the validation operator
      Given a signed-in user with the validation_operator persona
      And the user has only interrupted validation recovery access for the assigned attempts under IT-96
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | inspect an overdue attempt |
        | check whether its worker is active |
        | recover a committed result after response loss |
        | recover confirmed abandonment without an actionable result |
        | refer a payment discrepancy to finance |

    @IT-97R13S2
    Scenario Outline: Reject prohibited actions for the validation operator
      Given a signed-in user with the validation_operator persona
      And the user has only interrupted validation recovery access for the assigned attempts under IT-96
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | declare abandonment on timeout alone |
        | rerun a committed attempt |
        | charge twice for one result |
        | restore credits for an active worker |
        | grant extra credit for a covered resubmission |
        | approve refunds |
        | edit balances manually |
        | override findings |

  @IT-97R14
  Rule: Access administrator access stays within the assigned scope

    @IT-97R14S1
    Scenario Outline: Allow authorized actions for the access administrator
      Given a signed-in user with the access_administrator persona
      And the user has only delegated access management for other users in account A only
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | assign an approved persona |
        | revoke an approved persona |
        | grant an approved permission |
        | revoke an approved permission |
        | inspect effective assignments |
        | investigate access discrepancies |
        | record an authorized change with actor, time and scope |

    @IT-97R14S2
    Scenario Outline: Reject prohibited actions for the access administrator
      Given a signed-in user with the access_administrator persona
      And the user has only delegated access management for other users in account A only
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | raise their own access |
        | grant beyond delegated authority |
        | read appraisal contents |
        | issue refunds |
        | skip the audit record |
        | erase prior changes |
        | grant access through RDF alone |

  @IT-97R15
  Rule: Auditor access stays within the assigned scope

    @IT-97R15S1
    Scenario Outline: Allow authorized actions for the auditor
      Given a signed-in user with the auditor persona
      And the user has only read-only access to the approved audit evidence
      When the user requests permission to <action> through the API
      Then authorization succeeds for that action in the assigned scope

      Examples:
        | action |
        | inspect access changes |
        | inspect transaction history |
        | inspect recovery evidence |
        | compare SQLite with derived RDF |
        | document an exception in the audit report |
        | refer an exception to the responsible operator |

    @IT-97R15S2
    Scenario Outline: Reject prohibited actions for the auditor
      Given a signed-in user with the auditor persona
      And the user has only read-only access to the approved audit evidence
      When the user attempts to <action> through the API
      Then the operation is refused without disclosing protected data or changing business records

      Examples:
        | action |
        | edit evidence |
        | delete evidence |
        | change user permissions |
        | repair records |
        | replay transactions |
        | trigger synchronization |
        | approve refunds |
        | restore credits |
        | read unrelated reports |

  # Pre-commit evidence review. Never start either batch file from inside pytest.
  # See docs/methodology/otdd-development-flow.md, Two-phase regression.
  @IT-97R16
  Rule: Preserve existing workflows and require both regression phases before commit

    @IT-97R16S1
    Scenario: Verify IT-97 acceptance coverage on the candidate revision
      Given an inventory of the executable IT-97 acceptance cases and their scenario IDs
      When the focused IT-97 test results are reviewed
      Then every required automated case has a passing result including each example
      And missing, skipped or failed required cases prevent acceptance
      And manual evidence checks are recorded separately from automated results

    @IT-97R16S2
    Scenario: Require a successful unattended phase
      Given the focused IT-97 checks passed and UAD and GraphDB are ready
      When the reviewer inspects the run-regression-phase-1.bat evidence
      Then regression-phase-1.log reports all selected tests finished and exit code 0
      And regression-partition.ttl records Phase 1 completion for that run
      And a failed or incomplete Phase 1 prevents proceeding to Phase 2

    @IT-97R16S3
    Scenario: Require a successful interactive phase on the same revision
      Given Phase 1 passed and two development credits were replenished
      And the candidate and test selection are unchanged
      When the reviewer inspects the run-regression-phase-2.bat evidence for the same run
      Then the interactive sign-in checkpoints were completed
      And regression-phase-2.log reports all selected tests finished
      And the Phase 2 and combined exit codes are both 0

    @IT-97R16S4
    Scenario: Preserve the existing appraiser journey after persona migration
      Given an existing appraiser with an active membership, validation and review permissions and sufficient development credits
      When the appraiser signs in, selects the authorized account and submits a report
      Then the appraiser can inspect the first actionable result and cycle history
      And a covered resubmission incurs no additional debit
      And a request for an unauthorized account is rejected
      And after sign-out the previous session cannot reopen protected results

    @IT-97R16S5
    Scenario: Prove complete regression coverage without duplicate execution
      Given both phase logs and regression-partition.ttl identify the same run
      When the reviewer compares eligible, selected, started and finished test IDs
      Then the two selections are disjoint and together equal all eligible tests
      And each eligible test started and finished exactly once in its assigned phase
      And the combined exact-once check is true
      And missing evidence, mismatched runs, omissions or duplicates block acceptance
