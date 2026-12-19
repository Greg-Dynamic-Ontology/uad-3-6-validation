# UAD 3.6 and Stripe Checkout

UAD sells prepaid validation credit packages as **one-time purchases**. An authorized customer accepts a quote in UAD. UAD then creates a Stripe-hosted Checkout Session for that purchase. Customers enter payment details on Stripe.

Use **Payments → Build a payments page → Stripe-hosted Checkout**. The integration creates a session for each accepted purchase. It requires neither a reusable Payment Link nor a subscription.

## Implementation status

As reviewed on 2026-12-17, Stripe is the working choice for IT-82. ADR-0023 left processor selection open. The workflow below describes the intended integration.

- The repository contains UAD's quote, purchase, notification and reconciliation routes. The checkout provider is unset by default. The Stripe adapter was absent from the local checkout reviewed here.
- The IT-82R1S1 test simulates Stripe's HTTP responses. A passing offline test would demonstrate the request contract only.
- The existing notification route reads `Payment-Signature`. Stripe sends `Stripe-Signature`. Stripe-specific signature verification and translation into UAD's capture evidence are required before using this route with Stripe.
- Sandbox checkout, capture, production processing and bank receipt each require separate evidence.

## Customer purchase and validation

```mermaid
sequenceDiagram
    actor Customer
    participant UAD
    participant Stripe
    Customer->>UAD: Select a package and accept the quote
    UAD->>UAD: Check billing permission and record pending purchase
    UAD->>Stripe: Create Checkout Session for the quoted total
    Stripe-->>UAD: Session ID and hosted URL
    UAD-->>Customer: Open approved Stripe checkout
    Customer->>Stripe: Submit payment details
    par Browser return
        Stripe-->>Customer: Redirect to UAD
        Customer->>UAD: View recorded purchase status
    and Payment verification
        Stripe->>UAD: Send signed event
        UAD->>UAD: Authenticate event and verify capture
        opt Matching capture and no previous issuance
            UAD->>UAD: Record payment and issue quoted credits atomically
        end
    end
    opt Eligible retained report and available credits
        Customer->>UAD: Explicitly confirm resumption
        UAD->>UAD: Recheck permission, retention, integrity and balance
    end
```

**A browser return never authorizes credit issuance.** The customer can return before payment verification finishes. Show the recorded status and keep the purchase pending until UAD verifies capture. A closed browser must not prevent a verified payment from being credited.

## Integration contract

| Step | Responsibility |
| --- | --- |
| Quote | UAD lists packages at `GET /credit-packages`, creates a quote at `POST /credit-quotes` and records acceptance at `POST /credit-quotes/{quote_id}/accept`. |
| Checkout | `POST /credit-checkouts` rechecks billing authority, account ownership, request origin and quote validity. Commit the pending purchase before calling Stripe. Bind retries to the same account and purchase. |
| Stripe request | Verify the configured merchant. Use `mode=payment`, the UAD purchase ID as `client_reference_id` and a stable purchase-specific idempotency key. Charge one package at its entire quoted price in USD cents. Keep the credit count separate from the line-item quantity. |
| Destination | Check the returned session, environment, amount, currency and purchase reference. Enforce the approved HTTPS origin `https://checkout.stripe.com` before storing or returning the URL. |
| Capture | At `POST /payment-notifications`, verify the signature over the original request bytes using the correct endpoint secret. Match the payment, Checkout Session, merchant, environment, account, purchase, amount and currency against durable records. Hold mismatches for review. |
| Recovery | If notification delivery fails, an authorized reconciliation at `POST /credit-purchases/{purchase_id}/reconcile` queries Stripe and applies the same verification and duplicate protection. Never start another charge to recover a missing notification. |
| Resumption | Under IT-81, funding makes an eligible report available for explicit resumption. `POST /pending-submissions/{pending_id}/resume` uses the retained bytes. IT-77 and IT-87 govern schema checks and credit consumption. An expired report requires a new upload. |

## Merchant settlement

Stripe pays available proceeds to the designated business bank account. UAD issues the full quoted credit quantity after verified capture. Processing fees affect merchant proceeds only. One payout can include multiple payments, fees, refunds and adjustments.

Record the payout reference and reconcile its components separately. An approved bank connection does not demonstrate receipt of funds. A delayed or failed payout requires investigation without charging the customer again or automatically revoking credits.

## Verification before release

| Stage | Evidence to retain |
| --- | --- |
| Offline regression | IT-82R1S1 with synthetic credentials, an isolated store and simulated Stripe responses. Verify that checkout alone issues zero credits. |
| Stripe sandbox | Record the sandbox identity, hosted checkout, verified payment reference, one credit issuance, duplicate delivery handling and reconciliation after a missed event. Verify that cancellation and unpaid sessions issue nothing. |
| Production | Use a separately authorized procedure. Record checkout, capture, issuance, payout and bank receipt independently. Mark any unverified step as pending. |

The Stripe CLI is an optional developer tool for forwarding sandbox events. Use the signing secret for the actual event source. Keep credentials, raw webhook bodies, card details, banking credentials and appraisal XML out of Git, logs and verification notes. Use the approved settings loader for secrets.

## References

- [IT-82 acceptance scenarios](../../features/IT-82-connect-payment-processing-and-merchant-payouts.feature) and [ADR-0023](../decisions/adr-0023-payment-processor-connected-to-a-business-bank-account.md)
- [Stripe-hosted Checkout](https://docs.stripe.com/payments/checkout) and [Checkout Session creation](https://docs.stripe.com/api/checkout/sessions/create)
- [Webhook signatures](https://docs.stripe.com/webhooks/signature), [Checkout fulfillment](https://docs.stripe.com/checkout/fulfillment) and [payout reconciliation](https://docs.stripe.com/reports/payout-reconciliation)
