# UAD 3.6 Appraisal Validation Service

## Business overview for payment provider review

| Business detail | Information |
| --- | --- |
| Legal business name | Dynamic Knowledge Growth, LLC. |
| Business location | [Idaho Falls, Idaho, USA] |
| Website | [Public website or product information page] |
| Customer support | [Support email and phone number] |
| Launch status | In development, preparing for commercial launch |

## What we sell

We are developing an online service that helps real estate appraisers check residential appraisal reports before delivering them to a client. Our software reads an appraisal report in Uniform Appraisal Dataset (UAD) 3.6 XML format and checks it against the applicable file structure and data requirements published by Fannie Mae and Freddie Mac.

Customers pay for automated checks and a report of the findings. We do not prepare appraisals, determine property values, make lending decisions, or guarantee that a lender or agency will accept a report.

## Who uses the service

Our intended customers are independent appraisers, appraisal firms, appraisal management companies, and lenders. An appraiser can check a report during preparation to identify missing information, or run a final check before delivery. In either case, the appraiser decides how to resolve the findings.

## How we deliver the service

1. An authorized customer signs in and uploads an appraisal XML file.
2. The service checks the file against the UAD 3.6 schema at no charge. If the file fails, the customer receives the schema findings and can correct the file before proceeding.
3. Once the file passes the schema check, the service can run the paid data checks. The customer receives the results electronically through the account.
4. The customer can submit revised versions of the same appraisal for additional checks within the purchased allowance.

A completed validation can identify errors or missing information. Those findings are part of the service the customer purchased. If a technical failure prevents delivery of a usable result, the customer retains the credit or remaining allowance for that validation.

## What a customer purchases

For launch, we plan to sell packages of validation services through one-time purchases in US dollars. We use the term **validation credit** to count how many appraisal reports a customer can start validating.

**One credit covers one appraisal report, including the initial completed validation and up to ten completed resubmissions of that same report.** A passing result leaves any unused resubmissions available. A different appraisal requires its own credit, even if it concerns the same property.

For example, an appraiser uses one credit to check a draft, corrects the reported issues, and submits the revised report. After those two completed validations, the appraiser has nine included resubmissions remaining for that appraisal. Exhausting the allowance does not automatically charge the customer's card.

The proposed terms limit credits to our own validation service. Customers would have no ability to transfer credits between accounts, redeem them for cash, or spend them with another merchant. We may also offer complimentary introductory validations. These would be recorded separately and would not generate a payment or bank deposit.

## How we plan to process payments

We are evaluating Stripe Checkout for our initial launch. The customer would review the package price and quantity, then enter payment details on a page hosted by the payment provider. Our application would neither collect nor store full card numbers.

Before adding credits, our service would verify the completed payment directly with the provider and match it to the recorded purchase. A browser return alone would not release credits. Repeated payment notifications would grant the purchased quantity only once.

The provider would deposit proceeds into our business bank account. We would absorb processing fees and deliver the full package purchased. We would accept payment only for our own software service and would not collect or distribute funds on behalf of appraisers, lenders, or other third parties.

## Commercial terms for review

| Item | Proposed launch terms |
| --- | --- |
| Package quantities and prices | [List each package and price in USD] |
| Expected average and maximum purchase | [Average and maximum in USD] |
| Estimated monthly payment volume | [Expected purchases per month and total USD] |
| Customer locations | [Countries served at launch] |
| Expiration | [Specify terms for purchased and complimentary credits separately] |
| Refunds and cancellations | [Describe eligibility, request process, and timing, or link to the policy] |
| Service terms and privacy notice | [Public links] |

## Request for provider review

Please confirm whether you can support this prepaid validation service model. In particular, please let us know whether you apply limits to package size, unused credits, or the time between purchase and use, and what customer disclosures or supporting documents you require before we accept live payments.
