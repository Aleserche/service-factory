# Economic observability — current-state audit and gap analysis

Date: 2026-12-27. Branch: `feat/economic-observability` (synced with `origin/master` at
`4196666`).

## Current state

### What already exists

- The staged pipeline is fixed and versioned; model-calling stages are `spec_gate`,
  `planner`, `builder` and `verifier_repair`.
- `ModelAdapter.complete(ModelRequest) -> ModelResponse` covers scripted,
  OpenAI-compatible, OpenCode and routing adapters.
- `model_calls` persists logical call index, stage, attempt/turn, adapter, request
  digest, response, `tokens_in`, `tokens_out`, finish reason, error code, duration.
- `trace_events` / `trace.jsonl` record redacted model request/response, tool, stage,
  gate and transition events with duration and basic token fields.
- `HarnessMetrics` exports bounded-label per-run `metrics.json` / `metrics.prom`:
  stage runs/duration, logical model calls/duration/tokens, schema retries/errors, tools,
  context selected/available/compactions, checkpoints/resumes, limits, repairs, faults,
  human gate, run outcomes.
- `gate_evidence` records G1–G9 evidence with UTC timestamps; G3–G5 can run in parallel
  in isolated gate rooms.
- `run_metrics` merging covers resume, but counters are merged additively.

### What is recoverable from existing artifacts

- For finalized runs (including failed/rejected/limit runs with `metrics.json`):
  stage wall-clock, logical calls, input/output tokens, schema retries, repair attempts,
  tool counts/durations, gate statuses, run status/error code, trace events.
- From `runs/<run_id>/state.sqlite3`: per-model-call stage, attempt, call index, adapter,
  status, tokens in/out, duration, finish reason, error code, created_at; gate evidence
  facts and timestamps; approvals; checkpoints counters.
- Model identity is recorded only incidentally (approval note, README/summary docs), not
  in run config/state for legacy single-provider live runs.

### What is missing or ambiguous

- No physical API request ledger; router fallback attempts are collapsed into one logical
  call and failed provider attempts leave no row.
- Usage parsing keeps only prompt/completion tokens and turns missing usage into `0`.
  Cached input, cache write, reasoning, total tokens and provider cost are not captured.
- `attempt` means schema attempt in structured calls and turn number in tool loops; there
  is no explicit retry reason, fallback index, repair cycle or logical/physical link.
- No pricing layer. `max_cost_usd` / `LimitTracker.record_cost` exist but are never
  invoked; checkpoint `cost_usd` is always 0.
- Context metrics are coarse: char/4 estimates, last selected/available gauge per stage and
  a compaction counter. There are no component breakdowns, unique introduced units,
  repeated context, compaction savings, cache ratio, input/output ratio or CAF.
- Timing has only stage wall-clock and per-model/tool durations. Gate execution spans and
  parallel overlap are not separated from wall-clock; timestamps are second granularity.
- Crash/resume: pending/failed logical model call rows are overwritten by
  `restart_model_call`; a pending provider call may have been billed, but this is not
  represented. Metric merges are additive and rely on builder gate-results special casing.
- Failed attempts: failure stage/classification, manual interventions and economic data
  are not part of published evidence; `docs/live-runs/summary.json` records only minimal
  failed-attempt metadata.
- No KPI layer, cohort/attempt grouping, zero-denominator rules or unavailable status for
  independent acceptance / quality level.
- Historical live runs: 16 live runs exist locally (11 on 2026-12-26: 3 pass, 8 non-pass;
  5 on 2026-12-27: 3 pass, 2 non-pass). Tokens/time are recoverable; cached/reasoning
  fields, provider cost, exact model attribution for every failed run, and pricing are
  not. All report `factory_version: 0.1.0` although code changed between dates, so
  cross-date comparison is descriptive, not a controlled experiment.

## Gap analysis

| Area | Gap | Resolution in this change |
| --- | --- | --- |
| Physical requests | No per-attempt provider ledger/provider/model identity/fallback | Append-only `model_api_requests` table; recording wrapper around providers; routing attempt index; explicit reasons |
| Usage semantics | Missing fields become zero; cached/reasoning/cache-write/cost dropped | `ModelUsage` with nullable fields, source/semantics, subset validation, total source; adapters populate measured/fixture/unavailable |
| Retry/fallback | Reason and physical attempts lost | Context scope records initial/tool/schema/unavailable/resume reasons and fallback index; cache replay and duplicate responses create no paid request |
| Crash/resume | Pending rows overwritten; additive merge risk | Pending requests marked `interrupted_unknown` with unknown billing; replacement row `resume_recovery`; economics derives from ledger |
| Context | No component/unique/repeat/CAF metrics | Deterministic context analyzer, salted digests, context tables, compaction savings; measured/estimated CAF and CAF proxy |
| Time/parallel | No operation spans/overlap | `operation_spans` for stages and gates; operation sum vs wall vs overlap |
| Cost/pricing | No pricing layer or modes | Separate versioned catalog; PAYG/subscription/credit/free/local; provider vs estimated; reprice without rerun |
| Failed runs | No classification/economics/uncertainty | Unified attempt report for all statuses, failure stage/class, manual interventions, unknown billing; legacy reconstruction |
| KPIs | None | Deterministic cohort aggregation with explicit formulas, coverage and unavailable reasons |
| Acceptance | No independent acceptance | Optional acceptance file; absent acceptance yields unavailable, never G1–G9 fallback |
| Artifacts | Schemas strict; no economics report | Separate `economics.json` / `economics.md` and aggregate historical report; existing schemas unchanged |
| Prometheus | Bounded labels constraint | Existing families unchanged; detailed model/provider/pricing dimensions stay out of Prometheus labels |

## Non-goals

- No paid model runs or new pricing assumptions.
- No pipeline/gate semantics changes; no new LLM calls.
- No new infrastructure (existing SQLite and run files are sufficient).
- No automatic independent acceptance workflow.
- No retrospective mutation of committed historical evidence; new reports are generated
  from local run stores and clearly mark unavailable fields and attribution provenance.
