# ADR-0025: Appraiser-Level Accounts and Client Rosters

- Status: Proposed. Option A and the proposed term names were approved by Greg
  on 2026-12-10; the outstanding decisions below remain open.
- Date: 2026-12-10
- Related decisions: ADR-0017 (IRI and Collision Policy), ADR-0022 (UAD 3.6
  MVP Commercialization Features), ADR-0023 (Payment Processor Connected to a
  Business Bank Account), ADR-0024 (Protected Configuration for Payment Secrets)
- Related iterations: IT-85 (Verify appraiser accounts and serve client
  rosters), IT-79, IT-80, IT-81, IS-5
- Scope: Who UAD's customers are, how appraisers are verified, and how
  lenders and AMCs relate to the appraisers who validate reports for them

## Context

A UAD 3.6 appraisal report is prepared and signed by a licensed appraiser
and delivered to the GSEs through the lender. Appraisers are therefore the
people who produce the XML that UAD validates. Lenders and appraisal
management companies (AMCs) order appraisals and receive the reports, and
they may want evidence that a report passed validation before delivery.

Greg's direction (2026-12-10):

- The MVP customer is the individual appraiser.
- Appraisers are licensed, and the license number can be checked at signup.
- An introductory incentive of about $50 should be possible without abuse.
- Later, lenders or AMCs may register their roster of appraisers. Work stays
  at the appraiser level, and the lender or AMC receives reports.
- The relationship is many-to-many: one appraiser works for many clients,
  and one client works with many appraisers. A join ("zipper") table in SQL
  is the familiar shape, and the same can be designed in RDF.

### Current state (observed 2026-12-10)

- UAD already has customer accounts, users, and memberships. In RDF a
  membership is a node of type `customer:Membership` with `customer:account`,
  `customer:user`, `customer:role` and `customer:active`, in the
  `urn:uad:customer:` namespace (`app/adapters/customer_rdf_store.py`).
- Roles include owner, billing administrator, reviewer and validator.
  Credits belong to customer accounts (IT-18, IT-80).
- Introductory grants and their protection are specified in IT-80 and IS-5.
  The $50 offer has not yet been converted into a credit quantity.
- The ASC National Registry is the public national record of state-licensed
  appraisers. A web search on 2026-12-10 found no documented official API,
  but archived ASC pages describe a free public download of public license
  data. Current terms and format must be confirmed on asc.gov. Documented
  only through archived and third-party pages; not verified here.

## Decision (Option A approved 2026-12-10)

### 1. The appraiser is the primary customer

An appraiser has their own customer account, owned by the appraiser. Their
validations, history and own credits stay in that account in every phase.
Clients never take ownership of an appraiser's account or work.

### 2. Verify appraisers by license at signup

- The appraiser supplies a license number and issuing state.
- UAD checks them against ASC National Registry data: the license must exist,
  be active, match the state, and match the account holder's name.
- UAD records the license number, state, verification date and a reference
  to the registry record or data snapshot used.
- A license number and state may be verified for only one UAD account.
- If the registry cannot be checked, verification is pending. UAD does not
  assume success.

### 3. One introductory grant per verified license

The introductory grant is keyed to the verified license number and state,
not to an email address or account. This is the abuse control for the
proposed $50 incentive: a person cannot collect it again by opening new
accounts. Grant quantity, eligibility and protection remain governed by
IT-80 and IS-5. This ADR adds only the one-per-license key.

### 4. Clients keep rosters through a membership node

A lender or AMC is a separate customer account (a "client"). The client and
appraiser are linked by a **roster membership**, the RDF equivalent of a SQL
join table row with attributes. It follows the existing `customer:Membership`
pattern.

Terms (names approved by Greg on 2026-12-10, under ADR-0017):

| Term | Meaning |
| --- | --- |
| `customer:RosterMembership` | Class: one client–appraiser relationship |
| `customer:client` | The client customer account (exactly one) |
| `customer:appraiser` | The appraiser customer account (exactly one) |
| `customer:licenseNumber` | License number the client used to add the appraiser (string, kept as published) |
| `customer:licenseState` | Issuing state of that license |
| `customer:rosterStatus` | `active` or `ended` |
| `customer:effectiveFrom` | When the membership began |
| `customer:effectiveTo` | When it ended, if it has ended |

SHACL constraints (OTDD: written as tests first):

- Exactly one `customer:client` and exactly one `customer:appraiser`.
- `customer:licenseNumber` is a non-empty string, and leading zeros are
  preserved.
- `customer:effectiveTo`, if present, is not before `customer:effectiveFrom`.
- At most one active membership for the same client and appraiser. This is a
  SPARQL-based SHACL constraint, because core SHACL cannot compare across nodes.

Ending a membership sets its status and end date. It is never deleted, so
past reports stay traceable.

### 5. Each validation records the roster membership it ran under

A validation run for a client points to that roster membership. A validation
for no client points to none. This one link supports client reporting,
billing and audit without copying data into the client's account.

### 6. Client visibility

A client user sees only validations linked to that client's own roster
memberships. A client never sees an appraiser's work for other clients or
their own work. Authorization is checked on every request, as for existing
account data.

### 7. The ordering account pays

- A validation run for a client consumes a credit from the client account.
- A validation for no client consumes a credit from the appraiser's account.
- If the client has no credits, the validation is not charged to the
  appraiser instead. Recovery follows IT-81.
- The consumption record names the roster membership, so the client's bill
  and its report list agree.

## Options Considered

| Option | Summary | Outcome |
| --- | --- | --- |
| A. Appraiser-level accounts plus roster membership nodes | As above | **Approved** |
| B. Appraisers as users inside client accounts | Reuses existing account membership roles | Rejected: an appraiser working for several clients would have several separate histories and balances, and would lose their work when leaving a client |
| C. Direct property links (client `hasAppraiser` appraiser) | Simplest RDF | Rejected: a plain link cannot carry status, dates, license used, or the provenance that validations need |

## What This Makes Testable

- IT-85 acceptance scenarios: verification, the one-grant-per-license rule,
  roster rules, visibility and billing.
- SHACL shape tests for `customer:RosterMembership`, including the
  no-duplicate-active-pair constraint (ADR-0006, OTDD).
- Registry checks in tests use a recorded registry fixture. Tests never call
  ASC live.

## Outstanding Decisions

| Decision | Status |
| --- | --- |
| Approve option A and the proposed term names | **Approved by Greg, 2026-12-10** |
| How UAD obtains registry data (bulk download or another supported route), its terms of use, and refresh frequency | Open; confirm with asc.gov |
| Name-matching rule (exact, normalized, or manual review) | Open |
| Appraisers licensed in several states (one account, several licenses) | Open |
| Whether an appraiser must accept before joining a roster | Open |
| What an appraiser may see about each client | Open |
| Introductory credit quantity for the $50 offer | Open; IT-80 and IS-5 |
| Client reporting format and export | Open; later phase |

## Consequences

### Benefits

- Keeps the appraiser, who produces the report, at the center of the model.
- Supports many-to-many client relationships without duplicating accounts.
- Gives the introductory incentive a strong abuse control.
- Each validation carries one link that answers "for whom, and who pays".

### Responsibilities and Constraints

- Registry data is public but must be used under its published terms and
  kept current.
- A license used for identity checks is personal data. It must be shown only
  to the appraiser and the clients that hold a membership for it.
- Client accounts add authorization paths that need their own security tests,
  likely a future IS iteration.

## Implementation and Verification Status

Greg approved Option A and the term names on 2026-12-10. No registry integration, roster model, SHACL shape,
or billing change has been implemented or tested.
