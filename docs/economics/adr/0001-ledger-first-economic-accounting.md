# ADR 0001: Append-only economic ledger in RunStore

## Status

Accepted (2026-12-27)

## Context

Economic accounting must survive process crashes, resumes, routing fallbacks, retries and
duplicate responses without losing or double-counting provider usage. Existing
`model_calls` represents logical calls and is sometimes rewritten on resume; existing
metrics are merged additively across invocations. Neither can serve as the canonical
append-only record of physical provider requests.

## Decision

Add an additive `RunStore` schema migration (`user_version = 2`) with:

- `model_api_requests`: one row per physical provider request attempt, including provider,
  model, stage, logical call link, reason, fallback index, repair cycle, timing, outcome,
  billing certainty and normalized usage;
- `model_contexts`, `context_units`, `context_compaction_events`: context accounting
  (digests and estimated counts only, no raw content);
- `operation_spans`: stage/gate/group timing spans to distinguish wall-clock time,
  operation sum and parallel overlap.

Rows are inserted before the provider call and finalized after. Pending rows interrupted
by a crash are marked `interrupted_unknown` with `billing_status = "unknown"`; resume
creates a new row with reason `resume_recovery`. Cache replay and duplicate-response
faults create no new paid request. Aggregation reads this ledger; legacy runs without
ledger rows fall back to reconstructing from existing `model_calls`, trace and gate
evidence.

## Consequences

- Crash/resume cannot lose or overwrite incurred request attempts.
- Model/provider/pricing detail stays in ledger and JSON reports; Prometheus labels stay
  bounded.
- Existing store APIs and run artifacts remain compatible; fresh runs and old v1
  databases both work after migration.
