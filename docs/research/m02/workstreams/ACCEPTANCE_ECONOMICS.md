# Acceptance Economics — M02 methodology

Status: methodology proposal for M02 (Workstream E), 2026-12-28. This document adds
acceptance-pipeline accounting on top of the approved economic observability design in
`docs/economics/` and the frozen M01 re-evaluation evidence in
`docs/research/m01-reevaluation/`. It does not modify historical evidence or production
code. No new costs are measured here; the M01 numbers below are quoted or deterministically
derived from existing artifacts.

## 1. Accounting boundary and vocabulary

M01 economics measured **generation** only. Acceptance economics must account for the whole
path from a generation attempt to a justified, reproducible acceptance decision, including
attempts that are rejected. Stages are disjoint cost pools:

| Cost pool | What belongs in it | M01 status |
| --- | --- | --- |
| Generation | Physical model requests, cached/reasoning tokens, repair cycles, schema retries, generation wall-clock, tool time during generation | Measured usage; estimated USD from `config/pricing.json`; actual charge unavailable |
| Deterministic verification | G1–G9 gate/command spans, verifier/repair gate execution, gate re-runs, local VM/container resources consumed by verification | Gate/tool time measured; monetary compute cost unavailable (no approved resource tariff) |
| Independent review | Reviewer model calls/tokens, cache reads/writes, reviewer tool calls, reviewer session wall-clock, reviewer evidence storage | Usage/time measured via session records; monetary cost unavailable (no approved reviewer tariff) |
| Adjudication | Resolving reviewer disagreement, confirming/disproving blockers, resolving severity/classification conflicts, second-opinion or panel decisions, adjudication evidence recording | M01: not separately instrumented; no formal adjudication session; monetary unavailable |
| Human review effort | Owner approvals/decisions, manual interventions, human-gate wait, active human inspection/review time | Decision counts and wait time measured; active effort and monetary labor cost unavailable |
| Total acceptance pipeline | Sum of all pools above across all attempts in the cohort, including rejected attempts and review of rejected services | Measured usage subtotal only; total monetary cost **unavailable** |

Every numeric value carries a status from `docs/economics/metrics-spec.md` §2.3:
`measured`, `estimated`, `partial`, `unavailable`, `fixture`, or `zero_marginal`. Missing
data is never coerced to zero. A total is reported as `unavailable` if any contributing
component lacks a required value; component subtotals remain visible separately with their
own statuses and coverage. Hypotheses about savings are labelled **hypothetical** and never
enter measured or estimated totals.

### 1.1 Non-negotiable monetary rules

- **`$0.0` session-reported cost is not free inference and not an actual charge.** It is raw
  session telemetry from OpenCode, not a provider invoice, not a catalog tariff and not an
  explicit `zero_marginal` pricing declaration. For accounting it remains `unavailable`
  until an approved pricing catalog entry supplies an explicit basis (including an explicit
  `per_request = 0` if that is truly the billing rule).
- **No invented reviewer tariffs.** `config/pricing.json` (version `2026-12-28`, source
  `vendor-list-2026-12-28`) contains entries only for the three generation models
  (`muse-ember-1.1`, `hy4-flash`, `deepseek-v4.1-flash`). It has no entry for the reviewer
  model `openai/gpt-6.2-sol`. Reviewer USD cost is therefore `unavailable` with reason
  `reviewer_tariff_unavailable`; generation rates are never extrapolated or borrowed for
  review, compute or human effort.
- **Measured usage is preserved even when its monetary value is unavailable.** Token
  counts, requests, durations, tool calls and decision counts remain first-class results.
  Reprice later only from a versioned approved catalog; never mutate usage.
- **Actual provider charges remain unavailable** unless an invoice/billing export is
  captured. Tariff estimates are not billed amounts.
- **No silent allocation.** Shared or pooled costs are reported as pooled with an explicit
  allocation rule if one is approved; otherwise they stay attributed to the pool, not
  silently split across services.

## 2. Component accounting methods

### 2.1 Generation

Use the existing ledger semantics unchanged: physical provider requests, logical calls,
input/output/cached/reasoning/cache-write tokens, stage costs, repair/retry/fallback
decomposition, active wall-clock, and estimated cost from a frozen catalog. Cost per
successful service and generation-only cost per accepted service are generation subtotals
only and must never be labelled total acceptance pipeline cost.

### 2.2 Deterministic verification

Record per attempt: gate/command duration, distinct gate-group spans and parallel overlap
(never sum overlap as wall time), tool duration, gate retry/re-run counts, and verification
outcome (G1–G9). Do not add gate-group spans to wall-clock when they overlap; use span
wall time for time and record operation-sum separately. Compute/VM monetary cost is
`unavailable` unless an approved resource rate and measured resource quantities exist.
Resource telemetry (CPU, memory, disk) may be reported as measured usage, not monetized
without approval.

### 2.3 Independent review

Record per reviewer session: agent/reviewer identity, model identity, session ID, input
tokens, output tokens, reasoning tokens, cache-read tokens, cache-write tokens (if
reported), tool calls, duration, start/end timestamps, parallel wall-clock, mapped service
run ID after unblinding, findings by severity, verdict and score. Monetary cost requires
all required token classes measured and an approved tariff for the reviewer model in a
versioned catalog; otherwise it is `unavailable` while token/time/tool usage is reported.
For multi-reviewer or adjudicated review, keep each session separate so duplication and
adjudication are observable.

### 2.4 Adjudication

Adjudication is any post-review activity needed to turn reviewer outputs into one defensible
verdict: divergence resolution, blocker confirmation/disproof, score-arithmetic or citation
verification when it affects the verdict, second-opinion review, or panel decision. Record
per adjudication event: trigger/conflict type, reviewers involved, evidence consulted,
model/tool tokens and time, human time, outcome, and whether the verdict changed. If
adjudication was not separately instrumented, its cost is `unavailable` rather than zero.

### 2.5 Human review effort

Track separately: human decision count, approval wait time (excluded from active wall-clock),
active human review/inspection time if explicitly recorded, and manual intervention count.
Wait time is not effort. Monetary labor cost is `unavailable` without an approved rate; in
the meantime report counts and durations as usage.

### 2.6 Total acceptance pipeline and primary metric

For a cohort, total pipeline cost covers **all attempts and all reviews**, including
rejected services, repairs, retries and adjudication. Report both the component vector and
the combined value; the combined value is `unavailable` whenever a required component is
unavailable.

Primary metric: **Cost of Justified Reproducible Acceptance (CJRA)**.

```
CJRA = total acceptance pipeline cost (all attempts, all stages, all review/adjudication)
       --------------------------------------------------------------------------------
       number of accepted services with justified and reproducible acceptance
```

- `justified`: acceptance satisfies the frozen rubric with traceable evidence (no Critical/
  High findings, score at/above threshold, no unresolved core-contract violation, all
  findings cited to a bound snapshot), conflicts are resolved by recorded adjudication, and
  provenance is complete (factory git SHA, template/config/spec/rubric digests, reviewer
  model/session evidence, snapshot digest, pricing catalog version).
- `reproducible`: the same frozen inputs and protocol produce the same acceptance decision;
  deterministic gates repeat, evidence is independently checkable, and reviewer/adjudicator
  disagreement is resolved and recorded. Where review is repeated, report verdict agreement;
  M01 has one reviewer per service, so reproducibility is not estimable from M01.
- All rejected attempts and all review/adjudication cost remain in the numerator; rejected
  services do not enter the denominator.
- Always publish denominator count, numerator status and coverage. If the monetary numerator
  is incomplete, report `unavailable` with the reason and show the component vector and
  usage-denominated companions (tokens, requests, seconds, tool calls, conflicts) rather
  than fabricating a scalar.

## 3. M01 baseline with the extended boundary

Sources: `docs/research/m01-reevaluation/economic-report.json`,
`per-run-summaries.json`, `experiment-manifest.json`, `acceptance-records.json`,
`reviews/R1.md`–`R3.md`, `docs/economics/*`, `config/pricing.json`.

### 3.1 Generation usage (measured) and estimated tariff cost

All 83/83 physical requests have provider-reported usage. Generation monetary values are
`estimated` from `config/pricing.json` version `2026-12-28`; provider-reported cost and
actual charge are `unavailable`.

| Model / run | Reqs | Input | Output | Cached input | Reasoning | Unique introduced (estimated) | CAF (estimated) | Cache hit | Gate time (s) | Repair / schema retry | Verdict | Generation estimated USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| Muse Ember 1.1 `20261228T184403Z-pingpong-210c82` | 15 | 309,701 | 27,956 | 264,816 | 20,776 | 39,922 | 7.758 | 85.51% | 37.156 | 0 / 0 | Rejected | 0.013456182 |
| Hy4.1 Flash `20261228T184403Z-pingpong-60924b` | 44 | 1,417,462 | 38,063 | 1,350,912 | 19,202 | 57,973 | 24.450 | 95.30% | 52.560 | 1 / 0 | Accepted | 0.019406939 |
| DeepSeek V4.1 Flash 1214 `20261228T184403Z-pingpong-9ceec0` | 24 | 737,264 | 58,637 | 679,296 | 39,605 | 50,449 | 14.614 | 92.14% | 36.602 | 0 / 1 | Accepted | 0.045915288 |
| **Total / cohort** | **83** | **2,464,427** | **124,656** | **2,295,024** | **79,583** | — | mean 15.607 | 93.13% | **126.318** | 1 repair / 1 retry | 2/3 accepted | **0.078778409** |

Generation-only derived KPIs (all `estimated` monetary status): Cost per Attempt
`0.026259470`; Cost per Successful Run `0.026259470`; generation-only Cost per Accepted
Service `0.039389204`; failed-attempt cost `0.0` (0 failed attempts); repair overhead
`0.000999022` (1.268%); retry overhead `0.000212220` (0.269%). Active wall-clock sum is
`915.020 s` across the 3 attempts; parallel experiment makespan is `436.0 s`; these are
different time measures and must not be mixed.

### 3.2 Deterministic verification usage (measured time; monetary unavailable)

- Final G1–G9 pass: 3/3 attempts; 9 final gates each. One extra failed-then-passed G3
  sequence is visible on Hy4 (`gate_records`: 9 / 12 / 9).
- Gate/command span sum per run: Muse `37.156 s` (release_verify `23.856` +
  verifier_repair gate `13.300`), Hy4 `52.560 s` (`24.764` + `27.796`), DeepSeek
  `36.602 s` (`23.581` + `13.021`); total `126.318 s`.
- Generation tool duration: `0.627 + 0.692 + 0.624 = 1.943 s`. This is harness tool time,
  not arbitrary subprocesses inside release targets.
- Monetary verification cost: `unavailable` — no approved VM/container/compute tariff in
  `config/pricing.json` and no invoice. Do not invent a compute rate.

### 3.3 Independent review usage (measured) and monetary status (unavailable)

Three parallel fresh-context `final-reviewer` sessions on `openai/gpt-6.2-sol`, parallel
wall-clock `141.753 s`, sum of session durations `408.520 s`, 72 tool calls total. Monetary
cost: `unavailable` (`reviewer_tariff_unavailable`); `session_reported_cost` is `$0.0` for
each session and is **not** treated as free inference or actual charge.

| Review / service | Verdict | Session dur (s) | Tool calls | Input | Output | Reasoning | Cache read | Input+Output | Prompt incl. cache read | Prompt amplification proxy* | Findings (C/H/M/L) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| R1 / DeepSeek | Accepted | 134.030 | 24 | 73,426 | 4,565 | 1,179 | 464,194 | 77,991 | 537,620 | 7.322 | 0/0/6/2 |
| R2 / Muse | Rejected | 141.741 | 27 | 62,032 | 4,738 | 1,182 | 456,934 | 66,770 | 518,966 | 8.366 | 0/1/5/2 |
| R3 / Hy4 | Accepted | 132.749 | 21 | 95,349 | 4,799 | 862 | 493,565 | 100,148 | 588,914 | 6.176 | 0/0/6/3 |
| **Total** | 2 accepted / 1 rejected | **408.520** (sum) | **72** | **230,807** | **14,102** | **3,223** | **1,414,693** | **244,909** | **1,645,500** | **7.129** | 0/1/17/7 (25 rows) |

\* Prompt amplification proxy = `(reported input + cache read) / reported input` from
session token records. It is an observed ratio, not the CAF definition: reviewer sessions
were not instrumented with `context_units`, so unique introduced review context tokens and
canonical reviewer CAF are `unavailable`. `cache_write` was reported as `0` for all three
sessions. Reasoning is reported separately and is not added to output again.

Normalized review usage: per reviewed service = `76,935.7` input, `4,700.7` output,
`1,074.3` reasoning, `471,564.3` cache read, `548,500.0` prompt incl. cache read,
`81,636.3` input+output, 24.0 tool calls, `136.173 s` mean session duration. Per accepted
service (2 accepted; all 3 reviews costed in numerator) = `115,403.5` input, `7,051.0`
output, `1,611.5` reasoning, `707,346.5` cache read, `822,750.0` prompt incl. cache read,
`122,454.5` input+output, 36.0 tool calls. Reviewer prompt volume per service was `66.8%`
of generation input-token volume per service (`548,500` vs `821,475.7`) — a material
unpriced part of the pipeline.

### 3.4 Context amplification from M01

- Generation canonical `caf` (provider-measured input / `char_div_4_v1` estimated unique
  introduced context, status `estimated`): mean `15.607`; Muse `7.758`, Hy4 `24.450`,
  DeepSeek `14.614`. Deterministic `caf_proxy` values are `7.104`, `23.125`, `12.941`.
- Review prompt amplification proxy (above): `7.129` aggregate; R1 `7.322`, R2 `8.366`,
  R3 `6.176`. These two amplification measures use different denominators and are not
  directly comparable; reviewer CAF is unavailable.

### 3.5 Shared code, review duplication and attribution

- The three generated snapshots share byte-identical protected generator files; variation
  is confined to writable domain/use-case/unit-test files (M01 `LIMITATIONS.md`). Protected
  code is therefore generator-level shared output, not three independent achievements.
- Review duplication observed: 21 of 25 finding rows (7 recurring classes × 3 reviewers)
  report the same shared protected-code risks (poller death, worker-pool/probe starvation,
  pre-parse body limit, readiness metadata budget/topic side effect, late-ack
  metric/logging, broker duplicate test gap, OpenAPI self-reference). Four rows are
  single-reviewer observations. The worker-pool risk was classified High by R2 and Medium
  by R1/R3 on identical shared code, demonstrating both duplicated work and material
  inter-rater disagreement.
- Each reviewer independently spent `66,770–100,148` input+output tokens,
  `518,966–588,914` prompt tokens incl. cache read, and `21–27` tool calls over a full
  snapshot. Shared-code effort was repeated three times by design (blinded independence).
- **Cost attributable to shared components in M01 is `unavailable`.** The ledgers are
  stage/request-level and reviewer sessions have no per-file/per-component token tagging;
  byte-identical file evidence and finding-row counts do not quantify tokens or money spent
  on shared vs service-specific files. Future runs must tag cost pools by component:
  - direct attribution when an instrumented span/session action reads or verifies a known
    component;
  - otherwise keep shared cost pooled and apply only an approved allocation rule (for
    example per accepted service), recording the rule and version;
  - never infer per-component monetary cost from finding counts.

### 3.6 Adjudication and human effort in M01

- **Adjudication:** no formal adjudication session or conflict-resolution protocol is
  recorded. A primary verification step (score arithmetic, citation resolution, R2 blocker
  confirmation) occurred after reviews, but its tokens/time/tool usage are not separately
  metered in the economic artifacts. Formal adjudication cost is therefore `unavailable`
  (not zero), and severity disagreement remained a documented limitation.
- **Human effort:** one digest-bound approval decision per run (`human_decisions = 1`,
  `resumes = 1` each; 3 approvals total). Human-gate wait: Muse `79 s`, Hy4 `23 s`,
  DeepSeek `65 s` (total `167 s`), excluded from active wall-clock. Active human
  inspection time, manual edit count (`0`) and monetary labor cost are not measured;
  wait time is not effort and labor cost is `unavailable`.

### 3.7 Total acceptance pipeline result for M01

| Pool | Measured usage | Monetary status |
| --- | --- | --- |
| Generation | 83 requests; 2,464,427 input / 124,656 output / 2,295,024 cached / 79,583 reasoning; 915.020 s active wall-clock | `estimated` `0.078778409` USD from frozen generation catalog; actual charge `unavailable` |
| Deterministic verification | 27 final gate passes + 1 failed/re-run G3; `126.318 s` gate/command span sum; `1.943 s` tool time | `unavailable` (no approved compute tariff) |
| Independent review | 3 sessions; 230,807 input / 14,102 output / 3,223 reasoning / 1,414,693 cache read; 72 tool calls; 141.753 s parallel / 408.520 s summed | `unavailable` (`reviewer_tariff_unavailable`; session `$0.0` not a charge) |
| Adjudication | not separately instrumented | `unavailable` |
| Human review effort | 3 approvals, 3 resume interventions, 167 s gate wait; active effort not measured | `unavailable` |
| **Total acceptance pipeline** | Component usage above; mixed measured/partial coverage | **`unavailable`** — generation-only subtotal `0.078778409` USD is not a total |
| **Cost per Accepted Service (generation-only, historical provisional)** | 0.078778409 / 2 historical reviewer acceptances | `estimated` `0.039389204` (historical only; superseded for adjudicated cohort: 0 accepted → undefined/`unavailable`) |
| **Cost of Justified Reproducible Acceptance** | M02 adjudicated cohort: 0/3 accepted (all three rejected by adjudicated High NEW-01); historical 2/3 provisional no longer governs; adjudication/reproducibility protocol exists in M02 with adjudication cost not token-captured and review monetary cost missing | **`unavailable`** (zero-denominator and missing monetary inputs) |

## 4. Potential savings from evidence reuse — hypothetical, not measured

For a future arm that reviews shared protected files once and reuses that evidence across
`N` services, let `f` be the unknown fraction of review effort attributable to shared files.
With a baseline of `N` full reviews (`N` review-effort units), a shared-once plus
service-specific-delta design costs `f + N(1-f)` units, so gross nominal review-saving is
`(N-1)f` units (fraction `(N-1)f/N`). For M01 (`N=3`), savings are at most `2f/3` of review
effort:

- If `f = 0.25`: `0.5` review-unit saved (16.7% of 3 reviews).
- If `f = 0.5`: `1.0` review-unit saved (33.3%).
- If `f = 0.75`: `1.5` review-units saved (50.0%).
- Theoretical ceiling `f = 1`: `2/3` of review effort; on M01's `1,645,500` prompt tokens
  that is at most `1,097,000` prompt tokens avoided.

These are **hypothetical** arithmetic bounds, not measured savings. `f` was not measured in
M01, shared-code review may be required for independent verification of each service, and
reuse adds evidence-binding, invalidation when shared code changes, orchestration and
possible adjudication costs that must be subtracted. Monetary savings are `unavailable`
without an approved reviewer tariff; token savings remain hypothetical until A/B measured.
Analogous reuse of deterministic verification evidence is also hypothetical: M01 gate time
was not split by shared vs service-specific checks and every run executed its own gates;
potential compute-time savings cannot be claimed from 126.318 s of gate spans.

## 5. False acceptance vs false rejection framework

Classify every final verdict against a reference standard (adjudicated panel, repeated
independent reviews or seeded known-defect truth — a single reviewer is not ground truth):

- **False acceptance:** service accepted by the pipeline but not justified by the reference
  standard (e.g., shared High-severity defect missed or downgraded, unresolved core contract
  violation missed). Cost components: escaped-defect remediation/incident cost, rework
  generation/verification/review, downstream trust impact. In M01, if the shared worker-pool
  risk were High for R1/R3 as R2 rated it, their acceptance would fail the rule; thus
  false-acceptance risk is non-zero and unquantified.
- **False rejection:** service rejected by the pipeline but justified by the reference
  standard. Cost components: wasted generation/verification/review already incurred
  (measured usage available; generation USD estimated, review USD unavailable), rework or
  re-review cost, delay. For M01 the rejected Muse attempt consumed `15` generation
  requests, estimated generation cost `0.013456182` USD, and `66,770` review input+output
  tokens (`518,966` prompt incl. cache read, `141.741 s`); whether this was a false rejection
  cannot be determined from one reviewer.
- Report a confusion matrix (accepted/rejected × reference justified/unjustified), counts,
  rates, and component-wise cost vectors. Do not collapse to USD until escape and labor
  costs have approved inputs. Decision rule (parametric until then):
  `choose variant minimizing pipeline_cost + P(false_accept)·C_FA + P(false_reject)·C_FR`,
  subject to the constraint that acceptance is justified and reproducible. While `C_FA`,
  `C_FR` and review tariffs are unavailable, compare variants lexicographically on
  reproducibility and false-acceptance guardrails first, then on measured component usage.

## 6. Future comparison protocol: three review architectures

Predeclare a controlled comparison of:

1. **Full independent review (baseline):** fresh-context reviewer per service reviews the
   entire snapshot (M01 design).
2. **Shared component + service-specific:** review shared protected component once with
   bound file digests and evidence artifact; review each service-specific delta separately;
   bind reuse to exact digests and invalidate on any shared change.
3. **Shared component + service-specific + adjudication:** arm 2 plus a defined
   adjudication step for conflicts/severity disagreements (second reviewer, panel or
   fresh adjudicator) with recorded trigger and outcome.

Required controls and instrumentation:

- Same frozen factory SHA/config/template/spec/rubric/manifest, same model set and attempt
  count, predeclared repetition and order/concurrency plan; record all outcomes including
  rejected attempts.
- Approved, versioned pricing catalogs for generation **and** reviewer models before any
  monetary comparison; otherwise compare measured usage vectors and report money
  `unavailable`. Capture actual billing/invoice evidence if claiming actual cost.
- Freeze reviewer model/agent/effort, blinding, allowed inputs and tool access. Instrument
  each reviewer and adjudication session (tokens by class, cache read/write, tool calls,
  duration, per-component file/action attribution) and gate/tool spans per component.
- Reference standard for false acceptance/rejection (panel/adjudicated verdict or seeded
  defects) and a defined reproducibility check (repeat or second review agreement).
- Predeclared primary metric: CJRA with complete component coverage. Secondary metrics:
  total pipeline cost, review tokens per service, reviewer context amplification and
  unique/cached prompt usage, shared-component cost share, duplication count, adjudication
  overhead (events, tokens, time, human effort), inter-rater agreement/conflict rate,
  false-acceptance/false-rejection counts/rates, reproducibility/verdict agreement, and
  coverage/status for every field.
- Publish arm-level component vectors and statuses even when CJRA is `unavailable`; never
  replace missing review/adjudication cost with `$0.0`.

## 7. Prohibitions and open items

- Do not treat session-reported `$0.0` as free inference, zero marginal cost or an actual
  charge.
- Do not invent reviewer, compute or human tariffs; do not reuse generation rates for other
  models or resources.
- Do not present generation-only `$0.039389204` per accepted service as total pipeline
  cost; total pipeline cost and CJRA remain `unavailable` for M01.
- Do not report potential evidence-reuse savings as measured; label them hypothetical and
  net of orchestration/adjudication/invalidation costs.
- Open items before an M02 controlled comparison: approve a reviewer pricing catalog (or
  accept usage-only comparison), define component tagging for shared vs service-specific
  work, specify adjudication trigger/protocol and its instrumentation, define the reference
  standard for false accept/reject, and freeze the reproducibility check.
