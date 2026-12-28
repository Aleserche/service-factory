# Acceptance Economics Methodology (M02 Workstream E)

**Status:** methodology and measured M01 usage preserved separately from unavailable
monetary values. No invented reviewer tariffs; session-reported `$0.0` is not treated as
proof of free inference. Full detailed tables and formulas are in this document; the
cost of justified reproducible acceptance (CJRA) is the primary decision metric.

## Cost pools (never collapsed into "generation cost")

| Cost pool | What it covers | Status in available data |
| --- | --- | --- |
| Generation cost | Provider requests for spec/plan/builder/verifier/release model calls; measured usage × approved pricing catalog | M01 re-evaluation measured tokens and estimated generation-only USD `$0.078778409` (3 attempts); actual billing unavailable |
| Deterministic verification cost | CPU/wall time and infrastructure for gates/runtime/contract/broker tests (not just tokens) | Measured gate/verification wall time where retained; monetary cost unavailable (no compute tariff) |
| Independent review cost | Reviewer model tokens/time, context amplification, tool/CPU time | M01 reviewer tokens/time measured (input 230,807; output 14,102; reasoning 3,223; cache read 1,414,693; parallel wall 141.753 s); monetary unavailable (no approved reviewer tariff) |
| Adjudication cost | Additional independent reviewer tokens/time + primary evidence synthesis/reproduction | M02 adjudication reviewer token usage was not ledger-captured; wall/time and reports available; monetary unavailable |
| Human review effort | Human inspection/decision/approval time | Not instrumented in M01/M02 → unavailable |
| Total acceptance pipeline cost | Sum of above with status per component | Monetary total unavailable; measured usage/time subtotals preserved |

## M01 re-evaluation measured facts (frozen)

- 83/83 physical model requests; 3/3 generation attempts completed; 3/3 G1–G9 pass.
- Measured tokens: input 2,464,427; output 124,656; cached input 2,295,024; reasoning
  79,583; canonical `caf` mean 15.607 (`char_div_4_v1` estimated unique-context proxy;
  deterministic `caf_proxy` is a separate metric with mean ≈14.39); cache hit 93.13%.
- Generation-only estimated cost `$0.078778409`; historical provisional cost per accepted
  service `$0.039389204` (2/3 accepted under original single-reviewer verdicts).
- Reviewer usage (3 reviewers parallel): input 230,807; output 14,102; reasoning 3,223;
  cache read 1,414,693; session-reported cost `$0.0` is not an actual charge.
- Review prompt amplification proxy ≈ 7.129× = `(reported input + cache read) / reported
  input` across reviewer sessions (aggregate prompt incl. cache read 1,645,500 vs input
  230,807); reviewer prompt volume per service was **66.8%** of generation input-token
  volume per service (548,500 vs 821,475.7). This is an observed ratio, not the CAF
  definition; shared protected code means the same components were re-read by all
  reviewers.
- After M02 adjudication: accepted cohort 0/3; generation-only cost per adjudicated
  accepted service is undefined/unavailable (zero denominator); historical provisional
  value is not overwritten.

## Shared-code duplication and evidence reuse

M01 finding rows repeated across reviews because 40/40 protected files were identical;
21 of 25 finding rows repeated across reviews. Attributable review tokens for shared
components are **not instrumented** in the current reviewer usage logs (aggregate tokens
only), so shared-component cost is an estimate/unavailable, not a measured allocation.
Potential savings from shared-component review reuse are **hypothetical bounds only**
until a controlled architecture comparison measures tokens/time; they must not be
reported as realized savings. Adjudication adds measurable overhead that can offset
reuse savings and is included in the comparison.

## False acceptance vs false rejection

- **False acceptance:** a service is Accepted despite a real High/Critical contract,
  availability, security or data defect. Cost includes production impact, incident
  remediation, trust loss and retroactive research invalidation; M01's provisional
  R1/R3 accepted verdicts under the adjudicated High finding illustrate measurement
  risk (not a production incident claim).
- **False rejection:** a sound service is Rejected due to reviewer severity or score
  noise; cost includes wasted generation/repair/review effort, lost throughput and
  unnecessary remediation. Adjudication reduces false-acceptance risk but adds review
  cost; calibration fixtures measure agreement but cannot guarantee zero error.
- Decide with predeclared error costs and bounded review budget; never optimize only
  token count because a cheap acceptance with ungrounded verdict is not a valid outcome.

## Future comparison protocol (three architectures)

Hold artifact, spec, operational assumptions, rubric version, reviewer model pool and
budget fixed; run each architecture on the same benchmark set with fresh isolated
contexts:

1. **Full independent review:** every service reviewed end-to-end independently.
2. **Shared component review + service-specific review:** shared protected component
   evidence keyed by complete subject/context identity (ADR) reused only when valid;
   service-specific review freshly performed; integration review remains independent.
3. **Shared component + service-specific + adjudication:** add blinded severity
   adjudication on contested findings and recompute acceptance deterministically.

Record per arm: measured generation tokens/time/cost or unavailable, deterministic
verification time, reviewer tokens/time/context amplification, adjudication tokens/time,
human effort, acceptance/agreement/adjudicated verdicts, false-disposition analysis,
and whether any monetary value is unavailable. Primary metric: **cost of obtaining a
justified, reproducible acceptance** (quality/evidence correctness first, then cost),
not minimum review tokens. Publish hypothetical reuse savings separately from measured
outcomes and never present unavailable monetary costs as zero.
