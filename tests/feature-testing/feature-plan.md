Based on the two screenshots, I would focus on completing the existing features rather than introducing IT-78.

We are approaching the point where the priority should be **production readiness and revenue generation**.

## **1. Current feature coverage**

| Feature  | Purpose                                       | Visible test evidence |
| -------- | --------------------------------------------- | --------------------- |
| IT-66BR2 | Account-authorized report validation          | Not established       |
| IT-67    | Purchase validation credit packages           | Tests through R4S3    |
| IT-68    | Paid validation and coded resubmissions       | Not visible           |
| IT-69    | Credit refunds, disputes and history          | Not visible           |
| IT-70    | Customer onboarding information               | Not visible           |
| IT-71    | Validation capacity and performance           | Not visible           |
| IT-72    | Usage and closing-cycle demand                | Not visible           |
| IT-73    | Customer onboarding by invitation             | Not visible           |
| IT-74    | Customer onboarding by signup                 | Not visible           |
| IT-75    | Sign out of UAD                               | Three tests visible   |
| IT-76    | Verify GraphDB availability at startup        | Not visible           |
| IT-77    | Require schema success before data validation | Not visible           |

The screenshots establish the existence of files, not whether their tests pass or whether all scenarios have been implemented.

## **2. Recommended implementation order**

I would prioritize the remaining work by operational dependency rather than iteration number.

Proposed path to production

## **3. Immediate next steps**

1. Run the complete regression test suite.
2. Establish the current green baseline.
3. Reconcile the scenarios in IT-66BR2 through IT-77 against their corresponding PyTest files.
4. Identify missing scenario tests.
5. Resume OTDD with the highest-priority unimplemented scenario.

## **4. My recommendation for our next OTDD iteration**

**IT-76 — Verify GraphDB availability at startup**

There is little value in allowing a customer to purchase validation services if the underlying validation infrastructure is unavailable.

IT-77 would follow, ensuring that schema validation succeeds before attempting data validation.

However, before writing any tests, I would like to see:

- The latest regression test results.
- `IT-76-verify-graphdb-availability-at-startup.feature`
- `IT-77-require-schema-success-before-data-validation.feature`

That will allow us to use the existing Gherkin scenarios rather than inventing new ones.

The implementation order above is my proposed prioritization, not an established project decision. We should also verify the completeness of IT-75 and IT-66BR2 before declaring production readiness.

**Our objective remains getting UAD into revenue-producing operation so that we can return to Ontology Workbench development.**&#x20;