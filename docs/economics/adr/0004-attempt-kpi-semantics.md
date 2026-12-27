# ADR 0004: Attempt, failure and KPI semantics

## Status

Accepted (2026-12-27)

## Context

Service Factory has run statuses, logical model calls, repair turns and multiple kinds of
failure. Economic KPIs need one unambiguous unit of accounting and must not conflate
G1–G9 verification with independent acceptance or fabricate values when denominators are
zero.

## Decision

- An attempt is one `run_id` across all its resumes.
- A successful attempt is final `completed` status with G1–G9 passing.
- Cohort KPIs are computed deterministically over an explicit set of attempts; every KPI
  reports value/status/reason/coverage.
- Zero denominators and missing cost/usage/acceptance yield `unavailable`, with distinct
  reasons (`zero_denominator`, `independent_acceptance_unavailable`, incomplete cost).
- First-pass cohort key is `(service_name, spec_digest, model_identity, factory_version)`
  ordered by `(created_at, run_id)`; historical missing attribution is flagged.
- Independent acceptance and quality thresholds come only from an optional explicit
  acceptance file; G1–G9 never substitute for independent acceptance.
- Failure classifications and manual interventions are derived from durable state;
  interrupted pending requests carry explicit billing uncertainty.

## Consequences

- Failed attempts are accounted identically to successful ones.
- Costs/ratios stay unavailable rather than misleading when coverage is partial.
- Formula changes are auditable in the metrics dictionary and regression tests.
