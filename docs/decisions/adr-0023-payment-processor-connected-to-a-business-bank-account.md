Save as
# ADR-0023: Payment Processor Connected to a Business Bank Account

- Status: Proposed
- Date: 2026-12-07
- Related decision: ADR-0022 — UAD 3.6 MVP Commercialization Features
- Scope: Payment processing, validation-credit issuance, and merchant payouts

## Context

UAD 3.6 needs to accept customer payments for validation credits and receive
the resulting merchant proceeds in a business bank account.

Validation credits and money are separate records with different purposes.
UAD manages the customer's entitlement to validation services. A payment
processor handles customer payments and transfers merchant funds to the
designated bank account.

A complimentary beta credit grant provides a service entitlement without
a customer payment or bank deposit.

## Decision

Use a payment processor connected to a designated business bank account.

Consider Stripe as a candidate, subject to confirming whether a processor
has already been selected and whether its commercial and technical terms
meet the project's requirements.

This ADR does not finalize the processor selection, pricing, payout schedule,
or bank-account configuration.

Use provider-hosted payment-card entry. UAD must not collect or store customer
card numbers or card security codes.

## Division of Responsibilities

| Component | Responsibility |
| --- | --- |
| WorkOS | Customer identity and authentication |
| UAD 3.6 | Validation services, account authorization, purchase records, and validation-credit balances |
| GraphDB / RDF knowledge graph | Intended representation of credit transaction records, relationships, and provenance |
| Payment processor | Payment processing, provider-side refunds, and payouts |
| Business bank account | Receipt of merchant funds transferred by the processor |

The intended GraphDB responsibility must be reconciled with existing durable
payment and credit storage. This ADR does not assert that all current records
already reside in GraphDB or authorize an implicit storage migration.

## Money Flow

The intended flow is:

1. An authorized customer selects a server-priced credit package.
2. UAD records the purchase and its accepted terms.
3. The customer enters payment details through provider-hosted checkout.
4. The payment processor captures the customer payment.
5. UAD independently verifies the captured payment and its association with
   the recorded purchase.
6. UAD issues the purchased validation credits exactly once.
7. The processor makes merchant funds available under its settlement terms.
8. The processor transfers available funds to the designated business bank
   account under the configured payout arrangement.

Payment capture and bank payout are distinct events. A browser success
redirect is not proof of captured payment, and captured payment is not proof
that a bank payout has completed.

Purchased-credit issuance follows verified capture under the existing
payment requirements. It does not wait for a later bank payout.

## Purchased Credits and Processing Fees

Processing fees are a business expense. They must not silently reduce the
customer's purchased entitlement.

The customer receives the full package recorded in the accepted quote.
Merchant proceeds may be lower than the purchase amount because of processor
fees or other applicable adjustments.

### Illustrative Example

The following figures are arithmetic examples, not a processor quotation
or an approved UAD package:

| Item | Amount |
| --- | ---: |
| Customer payment | $50.00 |
| Assumed processing fee: 2.9% + $0.30 | $1.75 |
| Illustrative net merchant proceeds | $48.25 |
| Customer entitlement at the accepted purchase terms | Full $50.00 purchase value |

Actual fees and payout amounts depend on the selected processor agreement
and applicable adjustments.

The existing UAD catalog determines the number of validation credits issued.
This example does not establish a dollar-denominated stored-value balance,
a new $50 package, or a conversion between dollars and validation credits.

## Complimentary Beta Credits

The complimentary beta grant proposed in ADR-0022:

- Does not create a customer payment.
- Does not initiate a processor charge.
- Does not generate a bank deposit.
- Must be recorded as a complimentary grant with its own provenance.
- Must be protected against duplicate issuance.

The proposed $50 grant value must be mapped explicitly to the approved
validation-credit model before implementation. It must not be represented
as captured customer revenue.

## Verification and Provenance

Retain sufficient identifiers and records to trace:

- The verified customer account and authorized actor.
- The accepted quote, package quantity, price, currency, and catalog version.
- The provider checkout and captured payment.
- The resulting credit issuance.
- Any subsequent refund or credit adjustment.
- Merchant payouts and their relationship to processor reconciliation
  records, where supported.

Do not assume that one purchase corresponds to one bank deposit. Payout
reconciliation must account for the processor's grouping of payments, fees,
refunds, and other adjustments.

Retries and repeated provider notifications must not create duplicate
purchases or duplicate credit issuance.

Payment records and validation-credit records must remain distinguishable
even when linked through common provenance.

## Refunds and Adjustments

The processor performs the monetary refund. UAD records the associated
purchase and credit consequences under an explicitly approved refund policy.

This ADR does not establish:

- Refund eligibility.
- Treatment of already-consumed credits.
- Whether processing fees are recoverable.
- Chargeback or dispute handling.
- Automatic revocation of validation credits.

These policies require reconciliation with existing requirements and the
selected processor's capabilities.

## Outstanding Decisions

| Decision | Status |
| --- | --- |
| Existing processor selection, if any | Verify |
| Stripe or another processor | Open |
| Designated business bank account | Open |
| Processor account setup and business verification | Open |
| Payout schedule and reconciliation process | Open |
| Actual processing fees and commercial terms | Open |
| Refund and dispute policy | Open |
| Mapping the complimentary grant to validation-credit units | Open; related to ADR-0022 |
| Authoritative storage and GraphDB provenance integration | Reconcile with existing implementation |

## Consequences

### Benefits

- Separates customer service entitlements from merchant money movement.
- Keeps payment-card entry with the payment provider.
- Provides a path from captured customer payments to business-bank deposits.
- Preserves the full purchased entitlement despite merchant processing fees.
- Distinguishes promotional grants from paid purchases.

### Responsibilities and Constraints

- Production payment processing requires an appropriately configured processor
  account and connected business bank account.
- Payout timing and available funds depend on processor terms.
- UAD must verify payment outcomes independently and issue credits once.
- Financial reconciliation must distinguish capture, fees, refunds, and payouts.
- Existing payment and credit features must be reused rather than duplicated.

## Implementation and Verification Status

This ADR records a proposed architecture.

It does not claim that a processor has been selected, a business bank account
has been connected, or production charges and payouts have been tested.

Preparing this document does not configure payment services, initiate
transactions, issue credits, or modify application code.
