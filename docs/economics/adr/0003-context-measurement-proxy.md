# ADR 0003: Context measurement via deterministic estimator and content digests

## Status

Accepted (2026-12-27)

## Context

Provider APIs report aggregate input tokens but not how much context was system
instructions, tool definitions, history, tool results, selected context, repeated context
or compaction savings. Exact tokenizer-accurate per-component accounting is not available
without provider tokenizers or new dependencies.

## Decision

Use the existing deterministic `char_div_4_v1` estimator for context components and
unique introduced content units. Store only salted SHA-256 content digests, kind and token
estimates in the ledger; never store raw prompts or tool results. Define:

- unique introduced context = sum of unique content-unit estimates seen in the run;
- introduced/repeated per request from newly seen units;
- compaction savings = pre-estimate minus post-estimate;
- `CAF` primary = provider-measured cumulative input tokens / estimated unique introduced
  context (status `estimated`);
- `caf_proxy` = cumulative estimated request tokens / unique introduced context (fully
  deterministic fallback).

## Consequences

- Metrics are reproducible offline and in scripted mode.
- Mixed measured/estimated CAF is explicitly labelled; estimator limitations are
  documented. Cache-hit ratio uses provider-reported cached/input tokens only and is
  unavailable if either field is missing.
