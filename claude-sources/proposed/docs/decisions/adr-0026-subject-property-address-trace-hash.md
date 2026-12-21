# ADR-0026: Subject-Property Address Trace Hash

- Status: Proposed. The input fields, the separator, the normalization and
  the keyed hash were approved by Greg on 2026-12-10; the outstanding
  decisions below remain open.
- Date: 2026-12-10
- Related decisions: ADR-0022 (UAD 3.6 MVP Commercialization Features),
  ADR-0024 (Protected Configuration for Payment Secrets), ADR-0025
  (Appraiser-Level Accounts and Client Rosters)
- Related iterations: IT-68 (Authorize paid UAD validation and
  property-linked resubmissions), IT-73 (Onboard a customer by invitation),
  IT-25 (cycle identity and submission history)
- Scope: How UAD derives one stable, non-reversible identifier for the
  subject property of a submitted UAD 3.6 report, so reruns of the same
  property can be traced without storing or exposing the address

## Context

Greg's pricing for the beta (2026-12-10):

- Each paid validation run costs one credit, about $5.
- The $50 sign-up grant is therefore N = 10 introductory credits (IT-73).
- Reruns of the same property are included in the credit that paid for the
  first run, up to **10 runs per credit** (the first run plus 9 reruns) for
  the beta. The number must be a configured value so it can be raised if
  beta testing shows a need, without a code change. IT-68 already describes
  this allowance with a fixed 10; it will be amended to use the configured
  value.

To trace reruns, UAD needs to recognize that two submissions describe the
same subject property, even when the XML content and file names differ
(IT-68 Background). Greg proposed hashing the subject property's address
values.

### What the report contains (observed 2026-12-10)

- In the GSE UAD 3.6 schema (`specs/gse/Combined/GSE_UAD_3.6.0_v1.3.xsd`),
  the `ADDRESS` complex type has, in schema order: `AddressLineText`,
  `AddressUnitDesignatorType`, `AddressUnitIdentifier`, `CityName`,
  `CountyName`, `PostalCode`, `StateCode`, and `EXTENSION`. All are
  optional (`minOccurs="0"`).
- The project's sample report `data/UAD1007-baseline.xml` has exactly one
  `PROPERTY` with `ValuationUseType="SubjectProperty"`. Its address is
  `123 Falling Tree Ct`, `Treeville`, `Arboreal`, `12345`, `VA`, with no unit.
- IT-68R3S4 says "no cycle is inferred from filenames or property addresses
  alone." This ADR's hash is a trace identifier and does not change that
  rule (see Decision rule 6).

## Options Considered

| Option | Outcome |
| --- | --- |
| A. Store the address itself | Rejected: keeps borrower-related location data in every trace record |
| B. Plain SHA-256 of the concatenated values, no separator | Rejected: addresses are public and guessable, so anyone can hash candidate addresses and reverse it; without a separator, different addresses can run together into the same string |
| C. Keyed hash (HMAC-SHA256) of normalized values joined with a separator | **Chosen** (approved by Greg, 2026-12-10) |
| D. A commercial address-standardization service before hashing | Not now: cost and an outside data flow; reconsider after the beta (outstanding decisions) |

## Decision (proposed)

1. **Which address.** Use the `ADDRESS` element of the one `PROPERTY`
   element whose `ValuationUseType` is `SubjectProperty`. If a report has no
   such property, more than one, or no `ADDRESS` under it, UAD records no
   trace hash for that submission and does not guess one. Such a submission
   is never treated as a rerun of another property.
2. **Which fields, in a fixed order.** Use the text values only, not the XML
   markup, in this order regardless of the order in the file:
   `AddressLineText`, `CityName`, `CountyName`, `PostalCode`, `StateCode`.
   A missing field contributes an empty value, so the field positions never
   shift. (Whether to add the unit fields is open; see outstanding
   decisions.)
3. **Normalize each value** before joining: trim leading and trailing white
   space, collapse any run of internal white space to one space, and convert
   to upper case.
4. **Join with a separator.** Join the five normalized values with `|`.
   Greg's example becomes:

       123 FALLING TREE CT|TREEVILLE|ARBOREAL|12345|VA

5. **Keyed hash.** The trace hash is HMAC-SHA256 of that UTF-8 string, using
   a server-side secret key, written in lower-case hexadecimal. The key is a
   privileged secret under ADR-0024: it is prompted for by the local launcher
   or injected in shared environments, held in memory, never written to
   tracked files, logs or responses, and separate per environment. Proposed
   setting name: `UAD_PROPERTY_TRACE_KEY` (for Greg's approval). Each stored
   hash also records a non-secret key version label, so a future key change
   can be recognized.
6. **What the hash may decide.** The trace hash identifies "same subject
   property" for tracing, reporting and abuse review. It does not, by itself,
   make a run free. Under IT-68, a rerun is covered by an existing credit only
   when it is explicitly linked to that paid allowance (today, through the
   emailed resubmission code) **and** its trace hash matches the allowance's
   hash. This keeps IT-68R3S4: an address alone never opens an allowance,
   because addresses can be guessed or reused by another account. (Pending
   Greg's confirmation; see outstanding decisions.)
7. **Scope of a match.** Trace hashes are compared only within one customer
   account. A match in another account means nothing and is never disclosed.
8. **Runs per credit is configuration.** The number of runs one credit
   covers is a configured value, 10 for the beta. Proposed location: the
   application configuration (`config/configuration.ttl`, for example
   `cfg:validationRunsPerCredit 10`), validated at startup to be a positive
   whole number. The approved introductory grant, N = 10 credits, is
   configured the same way (IT-73).
9. **Not displayed.** The trace hash is not shown to customers and is not
   part of any report download. Diagnostics may name it by its key version
   and the first few characters only.

## What This Makes Testable

| Requirement | How it is verified |
| --- | --- |
| Correct input string | Pytest with `data/UAD1007-baseline.xml`: the input string is exactly `123 FALLING TREE CT\|TREEVILLE\|ARBOREAL\|12345\|VA` |
| Same property, different formatting | Pytest: varied case, extra spaces and reordered child elements give the same hash |
| Different property | Pytest: changing any one field gives a different hash |
| No subject property, several, or no address | Pytest: no hash is recorded and no rerun is recognized |
| Keyed, not plain | Pytest: the hash differs from plain SHA-256 of the input, and differs under a different test key |
| Key never exposed | Pytest: the test key appears in no log, response or stored row (as in IS-4R2S1 and IS-4R3S1) |
| Address alone never opens an allowance | Pytest under IT-68: a matching hash without the allowance link starts no free rerun |
| Runs per credit comes from configuration | Pytest: with an explicit test value (not 10), the allowance follows that value |

Tests use explicit test keys and test configuration values, never the
production key.

## Outstanding Decisions

| Decision | Status |
| --- | --- |
| Input fields, separator, normalization, keyed hash (rules 1 to 5) | **Approved (Greg, 2026-12-10)** |
| Include `AddressUnitDesignatorType` and `AddressUnitIdentifier`? Without them, two units in one building (for example two condominiums) produce the same hash | **Open: Greg.** Recommendation: include them, as empty values when absent, so the input becomes seven fields |
| Hash only traces, or can also make a rerun free (rule 6) | **Open: Greg.** Recommendation: the IT-68 link (the emailed code) decides, and the hash must also match |
| Setting name `UAD_PROPERTY_TRACE_KEY` | Open: Greg |
| Street-suffix and abbreviation standardization ("Ct" vs "Court", "VA" vs "Virginia", ZIP+4) | Deferred until after the beta; until then such variations count as different properties |
| Key rotation: a new key changes every hash, so existing allowances would no longer match | Open. Option: keep the old key version available for matching until open allowances expire |
| Retention of trace hashes | Open; to be settled with the planned customer-data protection ADR |
| Configuration property names for runs per credit and the introductory grant | Open; proposed in rule 8 |

## Consequences

### Benefits

- Reruns can be traced without storing the address.
- A guessed or reused address cannot reverse the hash or open an allowance.
- The rerun allowance and the sign-up grant can change after the beta
  without code changes.

### Responsibilities and Constraints

- The trace key is one more privileged secret to manage under ADR-0024.
- Minor address differences that normalization does not cover produce
  different hashes, so some genuine reruns may need the IT-68 code path or
  support help during the beta.
- A trace hash is still linked to a property, so it is treated as customer
  data, not as an anonymous value.

## Glossary

| Term | Plain meaning | In UAD this means |
| --- | --- | --- |
| Subject property | The property being appraised, as opposed to comparable sales. | The `PROPERTY` element with `ValuationUseType="SubjectProperty"` in the UAD report. |
| Rerun / resubmission | Submitting a corrected report for the same property again. | Covered by the credit that paid for the first run, up to the configured runs per credit (10 for the beta). |
| Runs per credit | How many validation runs one credit pays for on one property. | A configured value; 10 for the beta. |
| Allowance (entitlement) | The remaining included runs bought by one credit for one property. | IT-68's "paid validation allowance". |
| Hash | A fixed-length fingerprint computed from some data; the same input always gives the same fingerprint. | The trace identifier for a subject property. |
| Plain hash (for example SHA-256) | A hash anyone can compute from the input. | Rejected here, because anyone could hash guessed addresses and find a match. |
| Keyed hash / HMAC | A hash that also needs a secret key, so only the key holder can compute or check it. | HMAC-SHA256 with UAD's trace key. |
| HMAC-SHA256 | A standard keyed hash built on SHA-256. | The algorithm UAD uses for the trace hash. |
| Normalization | Rewriting values into one standard form before comparing them. | Trim, collapse spaces, upper case. |
| Separator | A character placed between fields so they cannot run together. | The `\|` character. |
| Collision | Two different inputs that produce the same hash. | Avoided by the separator and fixed field order; two units in one building would collide unless the unit fields are added. |
| Key version | A label that says which key produced a hash, without revealing the key. | Stored with each hash so key rotation can be handled. |
| Key rotation | Replacing a secret key with a new one. | Changes every hash, so old allowances need a plan (outstanding decisions). |
| Pseudonymous identifier | A value that stands in for personal data without showing it, but can still be linked to it by whoever holds the key. | The trace hash is one, so it is protected as customer data. |
| Address standardization | Converting address variants (Court, Ct.) into one official form, often with a postal database. | Deferred until after the beta. |

## Implementation and Verification Status

This ADR is a proposal. It changes no code, configuration or feature file.
IT-68 will be amended to reference it, with Greg's approval, when that
iteration starts. No secret value was used in writing it.
