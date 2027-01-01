# ADR NNNN — Separate logical correctness from operational performance

**Status:** Proposed  
**Date:** 2026-12-30  
**Related requirements:** IT-100R11S2–S10, IT-100R12S1–S2

## Context

UAD 3.6 follows the principle of **derivation over divination**: where
correctness can be established from explicit knowledge and governed
rules, it must not be inferred from statistical behavior.

For a fixed XML instance, approved constraint specifications, and relevant
validation configuration, the logical validation result is determined by
the applicable rules and evidence. The fact that a rule has passed in most
previous executions is not evidence that it passes for the present
instance.

A hosted deployment also has operational characteristics that are not
determined by the XML and constraint specifications alone. Network transit,
resource contention, server scheduling, host availability, and result
delivery influence the elapsed time of an execution. Two executions with
the same logical result may therefore take different amounts of time.

This does not require treating the validation algorithm as stochastic.
It recognizes that the complete operational state is not known or
controlled when predicting future execution times.

IT-100R12 requires a hosted pilot to inform the selection of the campaign
interval. The use of descriptive statistics for this purpose must not
weaken the deterministic validation and release architecture.

## Decision

Maintain a strict separation between logical correctness and operational
performance.

### 1. Logical correctness is derived

- Determine constraint findings from the XML instance, the applicable
  governed specifications, and the validation evidence.
- Compare observed findings with reviewed expected findings using
  explicit rules.
- Determine release eligibility from the applicable coverage and evidence
  requirements.
- Treat missing, ambiguous, or unavailable authoritative evidence as
  unresolved. Never replace it with a probable or statistically inferred
  PASS.

No mean, percentile, historical pass frequency, or performance estimate
may substitute for the evidence required to establish correctness.

### 2. Operational performance is measured

For each validation in a hosted pilot, record the elapsed interval from
dispatch to receipt of its correlated final result.

    t_i = received_at_i - dispatched_at_i

This interval includes upload, hosted processing, and result delivery.
It excludes the configured post-receipt pacing delay.

Review the complete set of 24 approved agency originals using the
observed count, minimum, maximum, arithmetic mean, median, and empirical
95th percentile (nearest-rank method).

These statistics describe the measured sample. They do not determine
whether any individual constraint or release passes.

Retain the underlying per-original measurements, the pilot identity,
the declared build and environment, and the operator's chosen campaign
delay. Do not substitute workstation measurements for hosted timing
evidence or invent missing measurements. An incomplete pilot does not
authorize a campaign interval selection under IT-100R12S2.

### 3. Campaign duration is derived from explicit inputs

For an uninterrupted sequential campaign containing N validations, with
a configured post-receipt delay d and actual end-to-end validation
durations t_i, the modeled elapsed duration is:

    T = sum(t_i) + (N - 1) * d

for N >= 1. No delay follows the final receipt.

Before the durations of future validations are known, use the measured
pilot mean as the estimated per-validation duration:

    T_estimated = N * mean(t_i) + (N - 1) * d

For an empty campaign, the estimated duration is zero. During execution,
update the remaining estimate from recorded durations and unexpired
pacing intervals.

The equation is derived from the sequential workflow. Its predicted
value remains an estimate because future hosted validation durations are
not known. Pauses, outages, and other unplanned interruptions are not
included in the uninterrupted projection.

The empirical 95th percentile of individual validation durations is not a
95th percentile of total campaign duration, a service-level guarantee, or
a proof about an unmeasured execution.

## Alternatives considered

| Alternative | Reason not adopted |
|---|---|
| Infer correctness from historically successful executions | Replaces required evidence with probability and can conceal a specific constraint mismatch. |
| Assume every hosted validation has a constant duration | Ignores operational variability and makes campaign planning unreliable. |
| Use workstation timing as hosted timing | Measures a different execution environment and cannot establish hosted performance. |
| Use empirical performance evidence only for planning | Adopted: preserves the logical architecture while supporting practical interval selection. |

## Consequences

- Deterministic validation outcomes and governed coverage evidence remain
  authoritative for correctness and release decisions.
- Operators obtain an empirically informed but explicitly conditional
  campaign duration estimate.
- Pilot measurements and delay decisions remain traceable to their declared
  build and environment. A different deployment requires relevant
  measurement evidence rather than an assumption of equivalent performance.
- Operational benchmarking does not introduce probabilistic validation
  rules or weaken existing acceptance criteria.

## Implementation and verification

The separation is exercised by IT-100R11 (sequential pacing, immutable
timing evidence, recovery, immediate closure, progress estimation) and
IT-100R12 (hosted pilot measurements and interval selection).

Relevant tests include:

- `tests/test_it_100_r11_s6_record_the_timing_evidence_for_each_file.py`
- `tests/test_it_100_r11_s7_continue_after_a_constraint_mismatch.py`
- `tests/test_it_100_r11_s9_finish_an_unattended_campaign_without_an_extra_delay.py`
- `tests/test_it_100_r11_s10_estimate_progress_from_the_remaining_intervals.py`
- `tests/test_it_100_r12_s1_benchmark_the_hosted_qa_build.py`
- `tests/test_it_100_r12_s2_choose_the_campaign_interval_using_measured_data.py`

Synthetic tests exercise the workflow but do not establish actual Railway
performance. A real hosted pilot remains necessary. Build and environment
labels declared by the pilot manifest are retained as provenance; they
are not independent attestation by the host.

## Governing principle

**Derive what can be derived. Measure what must be measured. Do not
confuse an operational estimate with a proof of correctness.**
