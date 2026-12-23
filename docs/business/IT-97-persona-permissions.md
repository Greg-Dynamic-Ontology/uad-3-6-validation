# IT-97 · Who can do what in UAD?

**Business requirements** · [IT-97 acceptance scenarios](../../features/IT-97-kinds%20of%20users.feature)

IT-97 defines 12 human personas. R1-R3 cover common controls. R4-R15 cover each persona in the order below. These are acceptance criteria. Implementation and regression testing are separate.

**CAN** assumes an explicit grant for the action, account, resource and environment. **CANNOT** describes the limits of that assignment. A second assignment applies only within its own scope. For example, a reviewer for a lender who is also an independent appraiser cannot use personal submission rights in the lender account.

| Customer personas | Internal Dynamic Ontology personas |
|---|---|
| [Appraiser](#1-appraiser) | [Developer](#6-developer) |
| [AMC administrator](#2-amc-administrator) | [QA staff](#7-qa-staff) |
| [Lender administrator](#3-lender-administrator) | [Customer support](#8-customer-support) |
| [Appraisal reviewer](#4-appraisal-reviewer) | [Financial operator](#9-financial-operator) |
| [Billing administrator](#5-billing-administrator) | [Validation operator](#10-validation-operator) |
| | [Access administrator](#11-access-administrator) |
| | [Auditor](#12-auditor) |

## How account permissions work

A persona describes a person's work. The four existing customer roles control account activities. Staff actions and client roster management require their own explicit permissions.

| Customer role | Activities within the authorized account |
|---|---|
| Owner | Manage membership and account closure, subject to account policy |
| Billing administrator | Buy credits and view balances, ledger activity, payments, refunds and invoices |
| Validator | Submit reports and manage validation cycles |
| Reviewer | View permitted reports, findings and cycle histories |

The billing administrator persona and role share a name. Assigning the persona alone does not unlock invoices. Likewise, an account owner needs a separate billing grant to purchase credits.

## Customer personas

### 1. Appraiser

**Scope** (IT-97R4) · Personal work and work for a selected, authorized client. For a sole appraiser, R4 requires granting all four roles on the individual account at setup. No employer or sponsor is required.

| CAN | CANNOT |
|---|---|
| Submit license details for verification and receive an introductory grant if eligible. | Verify their own license or claim another introductory grant by joining a new roster. |
| Submit, correct and resubmit reports under the validation-cycle rules. | Override a finding, alter validation history or restore credits manually. |
| Review their own authorized reports, findings and cycle histories. | Read another appraiser's private work. |
| Work independently or for several authorized AMCs and lenders. | Add themselves to a client's roster or charge a client after sponsorship ends. |
| Select the ordering client or run a personal validation. | Charge a personal account when the selected client lacks credits. |
| With personal billing access, buy credits and view personal balances, payments, refunds and invoices. | Inspect a sponsor's ledger or approve a refund. |
| With owner access, request personal account closure. | Close a sponsoring organization's account. |
| Request a refund for an eligible personal purchase. | Approve or issue the refund, or transfer credits between accounts. |
| Invite users as an authorized owner after conversion to a multi-user account. | Invite users while the account is individual or share login credentials. |

### 2. AMC administrator

**Scope** (IT-97R5) · The assigned appraisal management company (AMC). Managing the roster does not confer report review or billing rights.

| CAN | CANNOT |
|---|---|
| Add a verified appraiser to the AMC roster and end a membership while preserving history. | Create duplicate active memberships or change a lender's roster. |
| Manage sponsorship for validations ordered by this AMC. | Charge another client or take credits from the appraiser when AMC funds run out. |
| With reviewer access, inspect results recorded for this AMC. | See personal work or another client's reports because the same appraiser performed them. |
| With billing access, purchase AMC credits and review AMC invoices. | Adjust ledger entries or issue refunds. |

### 3. Lender administrator

**Scope** (IT-97R6) · The assigned lender. A relationship with an AMC does not automatically give the lender access to the AMC account.

| CAN | CANNOT |
|---|---|
| Maintain the lender's own roster of verified appraisers. | Enroll or remove appraisers on behalf of an independent AMC. |
| Manage sponsorship for work ordered under the lender's membership. | Redirect the cost to another lender, an AMC or the appraiser without authorization. |
| With reviewer access, inspect the lender's authorized validation history. | Retrieve an AMC's report solely because the lender financed the underlying loan. |
| With billing access, purchase lender credits and inspect lender transactions. | View a shared appraiser's personal credit balance or change validation outcomes. |

### 4. Appraisal reviewer

**Scope** (IT-97R7) · Reports assigned for customer review. This is a customer function separate from software testing.

| CAN | CANNOT |
|---|---|
| Read an assigned report and its validation findings. | Browse unassigned reports or reports in another account. |
| Compare available results and cycle history for that assignment. | Edit submitted reports, suppress findings or change the recorded outcome. |
| Identify issues for the appraiser to resolve. | Submit corrections, open a paid cycle or spend credits using reviewer access. |
| Use the review permission while the assignment is active. | Manage rosters, account membership or billing. |

### 5. Billing administrator

**Scope** (IT-97R8) · Customer finances for a specific account.

| CAN | CANNOT |
|---|---|
| Purchase credits for the designated account. | Award complimentary credits or change expiration rules. |
| Inspect the account's balance, credit ledger and purchase history. | Rewrite ledger entries or inspect another account's finances. |
| View invoices, payments and recorded refund status. | Approve, issue or mark a provider refund complete. |
| Investigate an account charge using financial records. | Open the underlying appraisal report, change findings or manage users through billing access. |

## Internal Dynamic Ontology personas

### 6. Developer

**Scope** (IT-97R9) · Authorized development environments and diagnostics.

| CAN | CANNOT |
|---|---|
| Develop, debug and test UAD with approved test data. | Read live customer reports through a developer assignment. |
| Inspect authorized, redacted diagnostics and reproduce defects. | Retrieve customer credentials or session tokens. |
| Exercise simulated payment and validation failures. | Issue real refunds, edit production balances or grant production access. |

### 7. QA staff

**Scope** (IT-97R10) · Approved test environments, identities and data.

| CAN | CANNOT |
|---|---|
| Run acceptance and regression tests with prepared accounts. | Reuse test permissions in production. |
| Test role boundaries and sponsored billing with test fixtures. | Access real appraisals or spend customer credits under QA privileges. |
| Record defects and verify fixes against expected outcomes. | Change customer findings, approve live refunds or grant staff access. |

### 8. Customer support

**Scope** (IT-97R11) · An authorized support case and the minimum information needed to resolve it.

| CAN | CANNOT |
|---|---|
| Check account status and explain onboarding or verification steps. | Mark a license verified or bypass authentication. |
| Review permitted transaction or validation status for a reported problem. | Browse report contents or unrelated customer records. |
| Refer billing discrepancies to financial operations and interrupted cycles to validation operations. | Issue refunds, restore credits, impersonate the customer or elevate privileges. |

### 9. Financial operator

**Scope** (IT-97R12) · Authorized financial cases and approved recovery workflows.

| CAN | CANNOT |
|---|---|
| Reconcile purchases, credits and provider transactions. | Directly edit balances or erase financial history. |
| With refund authority, initiate an eligible refund against the original purchase and hold the applicable credits. | Refund ineligible credits or bypass the required hold. |
| Investigate uncertain provider outcomes and reconcile verified results once. | Treat a timeout as proof of failure or duplicate a refund. |
| Review financial recovery exceptions. | Restore a validation cycle, change findings or grant staff privileges. |

### 10. Validation operator

**Scope** (IT-97R13) · Interrupted validation attempts under IT-96.

| CAN | CANNOT |
|---|---|
| Inspect overdue attempts and determine whether a worker is still active. | Treat elapsed time alone as proof of abandonment. |
| Recover a committed result when the response was lost. | Run the same attempt again or charge twice for that result. |
| Use controlled recovery for confirmed abandonment with no actionable result. | Restore credits for an active worker or award an extra credit for a covered resubmission. |
| Escalate a payment discrepancy to financial operations. | Approve refunds, manually change balances or override appraisal findings. |

### 11. Access administrator

**Scope** (IT-97R14) · Approved identity and access changes for other users within delegated boundaries.

| CAN | CANNOT |
|---|---|
| Assign or revoke approved personas and permissions within scope. | Elevate their own access or grant permissions beyond delegated authority. |
| Review effective assignments and investigate access discrepancies. | Use access administration to read customer reports or conduct financial operations. |
| Record changes with actor, time and scope in the authorized workflow. | Bypass audit recording, erase prior changes or grant access by editing RDF. |

### 12. Auditor

**Scope** (IT-97R15) · Read-only evidence within an approved audit.

| CAN | CANNOT |
|---|---|
| Inspect authorized access changes, transaction history and recovery evidence. | Edit or delete evidence or change a user's permissions. |
| Compare SQLite records with the derived RDF representation to identify discrepancies. | Repair records, replay transactions or trigger synchronization. |
| Document findings and refer exceptions to the responsible operator. | Approve refunds, restore credits or access unrelated reports. |

## Rules that apply to everyone

- Deny requests without the required grant, including direct API calls. Recheck permissions on each request.
- SQLite is authoritative. Commit assignment changes, audit details and pending RDF updates together. A stale GraphDB relationship cannot restore revoked access.
- Scheduled jobs use separate service identities. Attribute each action to the person or service that performed it.
- Preserve existing memberships during migration. Never infer staff access or license verification from an existing account.

## Approved sole-appraiser rules

IT-97R4S6-S10 apply even when the sole appraiser holds all four roles. The invitation restriction overrides the usual owner permission until conversion.

| Activity | Approved policy |
|---|---|
| Request an eligible refund | Allow the customer to request it. Reserve approval and execution for authorized financial operations. |
| Invite additional users | Require conversion to a multi-user account first. |
| Transfer credits between accounts | Prohibit customer-initiated transfers. |
| Share login credentials | Require each person to sign in with their own identity. |

**Related requirements** · IT-44 and IT-65 for account access, IT-80 and IT-90 for introductory credits, IT-83 for refunds, IT-85 for rosters and sponsorship, IT-91 through IT-96 for financial integrity and recovery, and IT-97 for personas and authorization.
