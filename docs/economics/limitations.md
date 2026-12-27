# Economic observability — known limitations

## Context measurement

- Component and unique-context token counts use the deterministic `char_div_4_v1`
  estimator (`max(1, len(text)//4)` for non-empty text), not a provider tokenizer. They are
  labelled `estimated` and do not account for message framing, tool-schema formatting,
  multimodal content or tokenizer differences.
- Provider `input_tokens` already includes framing and cached prompt tokens. Primary
  `CAF` divides provider-measured input tokens by estimated unique introduced context, so
  it is a mixed `estimated` metric; `caf_proxy` is the fully deterministic fallback using
  estimated request tokens for both units.
- Context units are salted SHA-256 content digests. Identical content blocks map to one
  unit; content identity cannot distinguish semantically similar but differently worded
  context.
- Compaction savings are estimator-based (`before` minus `after`). Compaction events are
  recorded only for the tool-loop budget path where compaction is applied.

## Usage and provider semantics

- Provider usage semantics documented here cover OpenAI-compatible chat-completions style
  responses: cached input is a subset of input tokens; reasoning is a subset of output
  tokens; cache write is a separate optional class.
- The OpenAI-compatible and OpenCode adapters do not receive a portable provider-reported
  cost field. `provider_reported_cost` is therefore unavailable for current live runs;
  adapters that expose explicit normalized cost and currency can populate it.
- Cache hit ratio requires both cached_input_tokens and input_tokens on every contributing
  request. Absent cached fields are treated as unavailable, not zero.
- Missing or invalid usage fields remain unavailable/partial and are never coerced to
  zero. `total_tokens` is derived from measured input+output only when the provider omits
  `total_tokens`; its source is recorded.

## Pricing and cost

- No prices, credit coefficients or OpenCode Go internal quotas are shipped. Estimated
  cost is available only with an explicitly supplied, versioned pricing catalog.
- Subscription allocated cost is unavailable unless the catalog supplies an explicit
  allocation rule. Marginal cost zero is reported without zeroing token/resource usage.
- Credit-to-USD conversion is available only when the catalog supplies an explicit
  value. Effective cost uses allocated cost when available, otherwise marginal cost, and
  the components remain separate.
- Cost KPIs require complete effective-cost coverage across the cohort. Partial known
  amounts are reported with `partial` status and never silently used as complete totals.

## Crash, resume and billing uncertainty

- A provider request interrupted in flight may already have been billed. If no response
  was committed locally, the ledger marks the request `interrupted` with
  `billing_status = unknown`; the replacement request is recorded separately as
  `resume_recovery`. Tariff estimates remain visible separately, but accounted cost stays
  partial/unavailable until provider-reported cost, explicit zero-charge pricing, or
  external billing evidence exists.
- A run migrated from schema v1 and resumed under v2 reconciles covered v2 ledger rows
  with uncovered pre-upgrade logical rows. Pre-upgrade usage is estimated proxy data, not
  provider-measured physical attempts; its cost coverage remains incomplete.
- If a database was already recovered under an older v2 revision that overwrote a pre-v2
  pending call, the original row cannot be reconstructed. Migration records the
  unrecoverable attempt count and reporting adds a synthetic interrupted proxy with
  unknown billing/tokens/time so coverage stays explicitly unverified and cost/usage stay
  partial rather than falsely complete.
- Pricing provenance (source/version), provider/model identifiers, currency/quota labels
  and independent reviewer identifiers are exported only as bounded safe identifiers;
  path/URL-like values are replaced with deterministic distinct pseudonyms
  `redacted_reference_<digest>` so export never merges accounting groups. Per-run
  pseudonyms are preserved in cohort reports (no re-hashing) so artifacts remain
  correlatable without revealing raw identifiers. Model identifiers outside the safe
  character set (for example containing `/`) are likewise pseudonymized rather than
  risking path disclosure.
- HTTP transport/error failures are conservatively marked with unknown billing unless a
  provider response supplied usage. There is no provider idempotency key mechanism.
- Cache replay and duplicate-response faults do not create paid provider requests. A
  duplicate response is an internal replay and is not counted as a new physical request.
- Active wall-clock excludes human-gate wait. Historical `metrics.json` wall-clock is the
  source when stage spans are absent.

## Stage timing and parallelism

- Parallel overlap is computed from new `operation_spans` gate and gate-group spans. Old
  runs do not have gate spans, so historical gate duration/overlap is unavailable rather
  than inferred from second-granularity evidence timestamps.
- Model API duration is the sum of request durations; tool duration is the sum of
  `tool_result` trace durations; operation sum does not include unmeasured orchestration
  overhead.
- Tool execution duration covers harness workspace tools, not arbitrary subprocesses
  executed by deterministic release targets.

## Historical live runs

- The 16 historical live runs in local `runs/` (11 from 2026-12-26, 5 from 2026-12-27)
  predate the physical ledger, context tables and gate spans. Their tokens/time are
  reconstructed from `model_calls`, `trace_events`, `gate_evidence` and `metrics.json`.
  Reconstructed legacy logical rows are exposed as physical-request proxies with estimated
  token provenance and unverified physical attempt counts; their cost coverage is not
  treated as complete even if a pricing catalog is later supplied.
- Cached/cache-write/reasoning tokens, provider-reported cost, context component/unique
  tokens, CAF and gate overlap are unavailable for historical runs.
- Model attribution is endogenous only where an approval note or committed document
  identifies the model; five 2026-12-26 failed runs have no direct model evidence and are
  reported as `unknown`. Attribution provenance is recorded in
  `docs/live-runs/economics/model-attribution.json`.
- All historical runs report `factory_version: 0.1.0`, but code changed between dates.
  Cross-date comparisons describe observations, not a controlled experiment. Single runs
  per model/date are not statistically significant.
- Independent acceptance and quality-level evidence do not exist for historical runs;
  corresponding KPIs remain genuinely unavailable and never fall back to G1–G9.

## Scope boundaries

- Economic reports are separate `economics.json` / `economics.md` artifacts; existing
  report and metrics schemas and bounded Prometheus labels are unchanged.
- Independent acceptance is an optional external JSON input; the pipeline never invents
  or auto-generates acceptance.
- First-pass grouping uses `(service_name, spec_digest, model_identity, factory_version)`
  ordered by `(created_at, run_id)`. Missing identity is grouped as `unknown` and flagged.
- Scripted fixture token values are labelled `fixture`, not `measured`.
