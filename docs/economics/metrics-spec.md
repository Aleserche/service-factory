# Economic observability and metrics specification

Status: approved design (2026-12-27)

## 1. Purpose and scope

Service Factory needs reproducible economic accounting for every generation attempt,
including failed attempts and interrupted processes. The accounting must answer:

- how many physical provider requests and logical model calls an attempt made;
- which tokens, time and cost each stage consumed;
- how much context was newly introduced versus repeatedly retransmitted;
- what failures, repairs, retries, fallbacks and manual interventions cost;
- which conclusions are measured, estimated or unavailable.

The implementation is deterministic. It never calls an LLM to calculate economics and
never changes pipeline order, gates, approval rules or stage semantics.

Scope boundaries:

- `packages/harness` owns the generic append-only accounting ledger, usage
  normalization, context accounting, pricing evaluation and deterministic aggregation.
- `packages/factory` owns CLI/report integration and the service-specific run lifecycle.
- Pricing data is external reference data and is never embedded in code, fixtures or
  historical artifacts shipped with invented rates.
- Scripted mode is fully supported; its usage is labelled `fixture`, never `measured`.

## 2. Accounting model

### 2.1 Attempt

An **attempt** is one `run_id`, including all resumes of that run. A new `factory run`
creates a new attempt. This unit is used for Cost per Attempt, First-pass Success Rate,
failure waste and Time per Successful Service.

An attempt is **successful** only when its final status is `completed` and all required
G1–G9 gates pass. A failed, rejected, limit-exceeded, interrupted or running attempt is
not successful.

### 2.2 Logical model call and physical API request

A **logical model call** is one row in `model_calls` (run + stage + model-call index).
A **physical API request** is one provider request attempt recorded in
`model_api_requests`. One logical call can produce zero, one or many physical requests:

- schema-validation retry creates a new logical call index;
- routing fallback creates several physical requests under the same logical call;
- a committed response reused after resume creates no new physical request;
- a duplicate-response fault returns a stored response without a provider call and
  creates no physical request;
- a pending request interrupted by process death remains in the ledger.

Only physical API requests contribute paid usage and estimated/measured cost. Logical
call counts are retained for operational context.

### 2.3 Measurement status

Every numeric economic value is reported with a status:

| Status | Meaning |
| --- | --- |
| `measured` | Provider-reported value recorded from an API response. |
| `estimated` | Deterministically derived value (pricing calculation, char/4 token estimate). |
| `fixture` | Recorded synthetic usage from a scripted fixture. |
| `partial` | Some contributing requests have the field and some do not; value covers only known records and is explicitly marked incomplete. |
| `unavailable` | The value cannot be determined. `value` is `null`; missing data is never coerced to zero. |
| `zero_marginal` | A known zero marginal cost (free/local/subscription marginal cost) with resource usage still recorded separately. |

`total_tokens` preserves provider-reported total when present; if absent and both input
and output are measured, it is derived with `total_tokens_source = "derived"`. Cached
input tokens and reasoning tokens are subsets and are never added to input/output totals.
Token counts are validated as strict JSON integers (booleans, numeric strings and
fractional/whole floats are rejected), non-negative and within the signed 64-bit range;
cached input must not exceed input, reasoning must not exceed output, and a merged/derived
total exceeding the signed 64-bit range is rejected before recording (provider responses
with out-of-range counts normalize to unavailable rather than overflow storage; invalid
scripted fixtures fail closed as adapter errors). Provider-reported cost must be a finite
non-negative number; infinite/NaN/non-numeric or float-overflowing huge integers are
rejected or normalized to unavailable and never emitted as invalid JSON. Pricing
arithmetic overflow (including currency conversion) yields unavailable (`cost_overflow`)
or a null converted amount rather than `Infinity`.

### 2.4 Provider usage semantics

Provider profile `openai_chat_completions_v1`:

- `prompt_tokens` / `input_tokens`: total input tokens, including cached input.
- `completion_tokens` / `output_tokens`: total output tokens, including reasoning tokens.
- `prompt_tokens_details.cached_tokens` (or top-level `cached_input_tokens` when the
  compatible provider emits it): subset of input tokens. Invalid values (negative or
  greater than input) are treated as unavailable, not clamped.
- `completion_tokens_details.reasoning_tokens` (or top-level `reasoning_tokens`): subset
  of output tokens. Same validation rule.
- `cache_write_tokens` (optional top-level or nested prompt details): separately reported
  token class; never added to input/output totals. If the provider does not report it,
  it stays unavailable.
- `total_tokens`: provider total when present; otherwise derived from measured input+output.
- Provider-reported cost is recorded only when a provider-specific adapter supplies it
  with a currency. OpenAI-compatible Chat Completions does not define a portable cost
  field, so current live adapters leave provider cost unavailable.

No double counting: total tokens = input + output (or provider total); cached and
reasoning are informational subsets; cache write is a separate class with explicit rate.

## 3. Durable ledger

A `RunStore` schema migration (user_version 2) adds:

- `model_api_requests`: append-only physical requests with stage, logical call link,
  attempt/turn, provider, adapter kind, model id, reason, fallback index, repair cycle,
  status, timing, outcome, billing certainty, normalized usage fields and usage source.
- `model_contexts`: one row per logical call context with per-category estimated tokens,
  introduced/repeated estimates and estimator version.
- `context_units`: unique content digests seen in a run, with kind and token estimate.
  Only salted digests are stored; raw prompts, tool results and file contents never enter
  the ledger.
- `context_compaction_events`: pre/post estimate and saved tokens per logical call.
- `operation_spans`: stage, gate and gate-group spans for wall-clock versus operation-time
  and parallel-overlap accounting; a gate group's identity is its inserted span id so
  concurrent or repeated verifier executions cannot reuse a group key.
- `counter_events`: durable `repair_attempt` and `schema_retry` increments with optional
  idempotency keys (schema retry replay cannot double count); migration backfills keys for
  older `schema_retry` events and removes any duplicate legacy increments.
- `run_migration_state` and `legacy_model_calls`: durable cutover boundary, unrecoverable
  legacy attempt count and snapshot of pre-upgrade `model_calls` rows. Fresh v2 runs record
  boundary `0` at run creation, v1→v2 migration records the pre-upgrade maximum id, and
  older already-v2 databases are backfilled from unlinked logical rows that precede the
  first ledger-linked call. The snapshot survives a resume that overwrites the logical
  row; replay rows after the boundary and fresh v2 logical rows never become legacy
  physical proxies. If an older already-v2 binary reused a pre-v2 pending logical call and
  recorded only a `resume_recovery` ledger request (no earlier ledger row for that logical
  call), the backfill records an unrecoverable-attempt count instead of reporting verified
  coverage; when the unrecoverable-count column is added to an existing schema it also
  recomputes counts for runs that already have a migration-state row from an earlier v2
  revision, ignoring resume-recovery calls already preserved by the legacy snapshot so
  the prior attempt is not counted twice.

Rows are written before a provider call (`pending`) and completed afterwards. A process
crash leaves the row pending; resume or reporting marks it explicitly as
`interrupted_unknown` with `billing_status = "unknown"` and never overwrites it with the
next attempt. The replacement request gets reason `resume_recovery`. Cache replay creates
no new request. Legacy runs without ledger rows are reconstructed from `model_calls`,
`trace_events` and `gate_evidence`; missing fields stay unavailable.

A run that started under schema v1 and is resumed under v2 reconciles both sources:
pre-upgrade calls from the migration snapshot (`legacy_model_calls`, bounded by
`run_migration_state`) are included as `legacy_reconstruction` proxies
(`request_source = mixed_ledger_and_legacy`), alongside v2 physical ledger rows. A
pre-upgrade pending call therefore remains an interrupted unknown-billing proxy even when
resume reuses and completes its logical `model_calls` row, and a fresh v2 logical replay
row without a ledger link is not counted as a physical request. Legacy proxy usage is
labelled `estimated` (not provider-measured); v1 zero token counts are ambiguous (old
adapters coerced omitted provider usage to zero) and stay unavailable instead of becoming
measured zeroes; physical attempt counts are marked unverified, and legacy-derived cost is
not treated as complete accounted cost. Counter increments (`repair_attempt`,
`schema_retry`) are appended to `counter_events` as they happen (schema retry events carry
an idempotency key, including backfilled older rows); resume seeds missing historical
increments from the maximum checkpoint counters before adding new events, and reporting
takes the maximum of event count and checkpoint counters. For unrecoverable older-v2
recoveries, aggregation adds a synthetic `legacy_reconstruction` interrupted proxy with
unknown billing, tokens, time and `error_code = interrupted_pre_upgrade_unrecoverable`
(matched to the resume request's stage/provider/model when available), emits warning
`legacy_pre_upgrade_attempt_unrecoverable`, and keeps physical coverage unverified and
cost/usage coverage partial rather than silently dropping the prior attempt. Pre-v2
timing, pricing fallback, and repair attempts remain explicitly qualified by completeness
flags.

## 4. Cost and pricing

Pricing is loaded from a separate versioned pricing catalog (`pricing_version`, source,
entries). A pricing entry is matched by `(provider, model_id)` and declares a billing
mode:

- `payg`: input, cached input, output, optional cache-write and reasoning rates per
  million tokens. Reasoning is included in output unless `reasoning_billed_separately`.
  A rate requiring a token measurement that is unavailable makes that request's estimated
  cost unavailable.
- `subscription`: marginal per-request cost must be explicitly declared; omission is
  `unavailable` (`subscription_price_unavailable`) and is never treated as free. Optional
  explicit allocated per-request cost and quota conversion are reported separately. If
  both marginal and allocated are omitted, accounting cost is unavailable; an explicit
  `per_request = 0` is a known zero marginal cost (`zero_marginal`). Allocated cost is
  unavailable unless supplied by an explicit allocation rule. Effective cost = allocated
  when available, otherwise marginal, with the basis recorded. Quota consumption
  (measured tokens and optional normalized units) is reported separately.
- `credit`: explicit per-request or token rates in the catalog's credit unit; credit
  consumption is reported separately; USD conversion exists only if the catalog supplies
  an explicit value.
- `free`, `local`: known zero marginal cost, with measured resource usage separate.

Cost fields on each aggregate keep provider-reported cost and estimated cost separate,
plus marginal, allocated, effective and quota/credit consumption. The effective accounted
cost used in cost KPIs prefers provider-reported cost when complete and otherwise
estimated cost. Missing cost is never treated as zero. Pricing changes never mutate usage:
re-running aggregation with a new catalog version recalculates cost only.

Billing uncertainty is separated from tariff estimates: a request with
`billing_status = unknown` (for example an interrupted pending request) still shows its
catalog tariff under `estimated`, but is excluded from `accounted` cost unless the
provider reported cost or the catalog explicitly guarantees a zero charge (`free`/`local`
or explicit zero marginal). Legacy reconstructed proposals are always excluded from
accounted cost—even under free/local or explicit zero-marginal pricing—so their cost
coverage remains unavailable/partial. Native quantities (`marginal`, `allocated`, `effective`, `credit`,
`quota`) are grouped by currency/unit (`*_by_currency`, `quota_by_unit`); scalar totals
sum only USD-converted values and never add USD to credits or tokens to request-quota
units. Provenance strings (pricing source/version, entry source, attribution source,
reviewer, provider/model identifiers, currency and quota labels) are bounded to safe
identifiers in exported reports; unsafe path/URL values are replaced with a deterministic
non-sensitive pseudonym `redacted_reference_<digest>`. The `redacted_reference_*` namespace
is reserved: literal identifiers in it are pseudonymized too, so a literal identifier can
never collide with a redacted identity. Distinct unsafe values receive distinct
pseudonyms, so redaction never merges separate models, providers, currencies or quota
units in accounting groups; the raw value is not present in the artifact. Per-run reports
mark their sanitized model metadata (`model.identifiers_sanitized = true`); cohort
aggregation preserves those pseudonyms when no attribution override is supplied so
cross-artifact model correlation stays stable, while attribution inputs are treated as raw
and sanitized. Unconverted token usage is always labelled `tokens`, never relabelled as a
configured request quota unit.

## 5. Context accounting and CAF

Deterministic estimator version: `char_div_4_v1` (`max(1, len(text)//4)` for non-empty
text, 0 for empty; existing harness estimator).

Per request, disjoint estimated categories are stored:

- `system_instruction_tokens`: system messages;
- `tool_definition_tokens`: serialized tool schemas;
- `selected_context_tokens`: first user message before any assistant turn;
- `conversation_history_tokens`: assistant turns and later user feedback;
- `tool_result_tokens`: tool-result messages.

`unique_introduced_tokens` is the sum of token estimates of unique content units
(salted digest + kind) introduced in the run; `introduced_tokens` per request is the sum
of newly seen units in that request. `repeated_tokens = estimated_request_tokens -
introduced_tokens` (clamped at zero), and repeated context is attributed to the stage
where it is retransmitted. Component categories use the same additive units as the
request estimate (whole serialized tool-schema array is one tool-definition unit), so a
first request with all-new content has zero repeated tokens.
`compaction_saved_tokens` is the sum of `max(0, before - after)` recorded by context
compaction events. Cache-hit ratio requires provider-measured cached and input tokens;
input/output ratio preserves fixture provenance and marks reconstructed legacy usage
`estimated`.

`cache_hit_ratio = sum(cached_input_tokens) / sum(input_tokens)` only when every
contributing request has both values measured; otherwise unavailable.

`input_output_ratio = sum(input_tokens) / sum(output_tokens)` only when complete and
output > 0; otherwise unavailable.

Context Amplification Factor:

```
CAF = cumulative input tokens / unique introduced context tokens
```

Primary `caf`: numerator is provider-measured input tokens (sum over physical requests),
denominator is `unique_introduced_tokens` (estimated with `char_div_4_v1`). It is
reported with status `estimated` (mixed measured/estimated units) and unavailable if
input tokens are unavailable or denominator is zero.

Reproducible fallback `caf_proxy`: numerator is the sum of estimated request tokens
across logical contexts, denominator is `unique_introduced_tokens`; both use
`char_div_4_v1`, so it is deterministic and available without provider usage. Limitations:
it does not reflect provider tokenizer differences, message framing, tool-schema
serialization details or cached prompt discounts.

## 6. Stage and time accounting

Per stage (`spec_gate`, `planner`, `builder`, `verifier_repair`, `release_verify`,
`dod_report`, plus `other` if encountered):

- logical model calls and physical API requests (by outcome);
- input/output/cached/cache-write/reasoning/total tokens;
- wall-clock duration (asserted active time; human gate wait excluded);
- model API duration (sum of physical request durations, including failed/fallback);
- tool execution duration (sum of tool result spans);
- gate/command duration (sum of gate spans, separate from tools);
- stage operation sum and parallel overlap: when gates run concurrently, sum of gate
  spans can exceed the gate-group wall span; overlap is reported explicitly and never
  presented as wall-clock time;
- cost components, share of total consumption, retry cost, repair cost, fallback cost.

Failure accounting for every attempt: failure stage, bounded failure classification,
consumed tokens/time, accumulated cost, repair attempts, schema retries, manual
interventions (human decisions + resume invocations), final outcome. An interrupted
pending request contributes explicit unknown billing uncertainty; cost ratios that depend
on complete cost are unavailable when coverage is incomplete.

Timing coverage is tracked explicitly. An unfinished stage span makes wall-clock time
`partial` (known elapsed time is retained) even when an older `metrics.json` exists; when
stage spans exist, total wall clock is at least the sum of known stage spans so a stale
metrics file cannot understate elapsed work. KPI consumers require `measured` wall-clock
time and otherwise return `time_incomplete`. Gate group keys are unique per inserted group
span (`verifier-attempt-<n>-g<span_id>`) so concurrent invocations, repeated verifier
attempts or resumes cannot merge spans; release target work is recorded as
`operation = release` spans and is unavailable (not zero) for runs without them.

## 7. KPI definitions

Let a cohort be an explicitly supplied set of attempt records (run ids). All formulas are
deterministic. A ratio/value is `unavailable` if its numerator/denominator data is
unavailable or if the denominator is zero; the result records the reason.

| Metric | Definition | Denominator / rules |
| --- | --- | --- |
| Cost per Attempt | total effective accounted cost / total attempts | All attempts; cost must be complete across cohort. |
| Cost per Successful Service | total effective accounted cost of all attempts / number of G1–G9 passing attempts | Denominator = successful attempts in cohort (each produces one passing service result); zero → unavailable `zero_denominator`. |
| Cost per Accepted Service | total effective accounted cost of all attempts / number of independently accepted attempts | Acceptance comes only from an explicit independent acceptance record (not G1–G9). No acceptance records → unavailable `independent_acceptance_unavailable`; zero accepted with records → unavailable `zero_denominator`. |
| Cost per Quality Level | total cost / attempts meeting an explicit independent quality threshold | Requires explicit quality evidence and threshold; otherwise unavailable. |
| First-pass Success Rate | successful first attempts / total first attempts | First attempt per deterministic cohort key `(service_name, spec_digest, model_identity, factory_version)` ordered by `(created_at, run_id)`; unknown identity is grouped as unknown and flagged. Missing identity is a limitation, not a success. |
| Overall Attempt Success Rate | successful attempts / total attempts | All attempts. |
| Repair Cost Ratio | repair cost / total cost | Repair cost = physical requests in `verifier_repair` repair turns (all requests in that stage whose repair cycle is set); ratios use complete cost coverage. |
| Failure Waste Ratio | cost of unsuccessful attempts / total cost | Unsuccessful = not G1–G9 passing completed. Cost coverage must be complete. |
| Retry Overhead Ratio | retry cost / total cost | Retry cost = physical requests with reason `schema_retry`, `unavailable_retry` or `resume_recovery`; fallback requests are reported separately as fallback cost (and separately in retry overhead only if reason is also a retry reason, counted once by request id). |
| Tokens per Successful Service | total tokens (input+output) consumed by all attempts / successful services | Requires complete measured/fixture usage and verified physical request coverage (legacy estimated proxies are unavailable with `physical_coverage_unverified`); zero successful → unavailable. |
| Time per Successful Service | active wall-clock time of all attempts / successful services | All attempts including failed; zero successful → unavailable. |

Cost KPI outputs include `status`, `value`, `numerator`, `denominator`, `reason`,
`pricing_version(s)` and `coverage` (counts of measured/estimated/unavailable attempts)
on both available and unavailable results so incomplete cost coverage remains auditable.

A missing independent acceptance never falls back to G1–G9.

## 8. Reports and artifacts

- Per-run files written beside report/metrics: `economics.json` (machine-readable) and
  `economics.md` (human-readable). `economics.json` includes a sanitized `requests` audit
  array keyed by physical request/ledger ID with provider/model/outcome/billing certainty,
  normalized usage and evaluated pricing fields (status, currency, pricing version/source,
  estimated/marginal/allocated/effective/quota/credit values). Existing `report.json`
  and `metrics.json` schemas stay backwards compatible; economics files are separate.
- Optional pricing/acceptance file errors never change run or approval outcomes; they are
  reported as warnings on stderr while the run/approval result stands. Cohort inputs with
  duplicate run IDs are rejected fail-closed.
- Aggregate cohort report via CLI/script writes machine-readable JSON and Markdown;
  historical sanitized output lives under `docs/live-runs/economics/`.
- Reports contain bounded classifications and digests only; no prompts, raw tool
  payloads, credentials, URLs, private addresses or machine paths.
- Prometheus labels remain bounded (existing families unchanged); provider/model/pricing
  identities are never Prometheus labels. Detailed economics stay in the JSON reports.

## 9. Independent acceptance input

Optional acceptance file (not required by the pipeline):

```json
{
  "schema_version": "1",
  "records": [
    {
      "run_id": "run-id",
      "accepted": true,
      "quality_score": 7.0,
      "quality_threshold": 7.0,
      "reviewer": "independent-reviewer"
    }
  ]
}
```

The pipeline never creates acceptance evidence automatically. Without records, acceptance
KPIs are explicitly unavailable.
