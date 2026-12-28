# M02 — Acceptance Reliability & Verification Engineering: Research Plan

- **Date:** 2026-12-28
- **Branch:** `m02-acceptance-reliability`
- **Scope freeze:** no new live generation attempts; no new paid providers; no budget increase; no generation prompt/context/routing optimization; historical evidence untouched; shared home-lab infrastructure untouched.
- **Inputs:** M01 re-evaluation `m01-reeval-20261228T184345Z` (factory SHA `a0bbe78db08181f44c2cc524843445c4880f2411`), reviews R1–R3, failure registry NEW-01…NEW-09 + residual M01-F05, frozen M01 rubric v1.

## Workstreams and execution

| Workstream | Question | Isolation | Output |
| --- | --- | --- | --- |
| A — Severity Adjudication | Resolve R1 Medium vs R2 High contradiction on identical protected code | 3 fresh reviewer contexts, same anonymized artifact/rubric/assumptions, no prior severity disclosed | `ADJUDICATION_REPORT.md`, `ADJUDICATED_ACCEPTANCE_RECORDS.*`, `adjudication/A*.md` |
| B — Shared Findings RCA | Verify shared digests, deduplicate NEW-01…09 + M01-F05 by root cause, gate escape, remediation/enforcement | fresh research context, read-only on historical workspaces | `workstreams/WORKSTREAM_B_RCA.md`, canonical `FINDINGS_AND_RCA.md` |
| C — Behavioral Reproduction | Reproduce confirmed defects before production code changes; define deterministic post-fix tests/mutations; close M01-F05 real-broker verification | separate temp copies; deterministic fakes; broker-backed test executed | `BEHAVIORAL_REPRODUCTION.md`, `reproduction/*` |
| D — Review Deduplication | Determine safe evidence identity/reuse split and negative scenarios; do not auto-integrate | fresh research context | `workstreams/REVIEW_REUSE_ADR.md`, `REVIEW_REUSE_THREAT_MODEL.md`, `scripts/m02_review_reuse_poc.py`, `POC_EVIDENCE.md` |
| E — Acceptance Economics | Extend cost methodology, distinguish measured/estimated/unavailable, no invented tariffs | fresh research context | `workstreams/ACCEPTANCE_ECONOMICS.md` |
| Rubric Calibration | Version severity rubric, add fixtures, measure independent agreement | 2 fresh reviewer contexts, fixtures only | `RUBRIC_V2.md`, `CALIBRATION_REPORT.md`, `calibration/*` |

## Implementation dependency order

1. Freeze reproduction evidence (C) and independent adjudication (A) plus RCA (B) before changing production code.
2. Calibrate rubric v2 in parallel (A-adjacent fixture work) without rewriting historical v1 records.
3. Implement minimal factory fixes in isolated single-owner tasks:
   - generated HTTP/app surfaces: bounded publish gate, async isolated probes, pre-parse body limit, OpenAPI metadata/public override, failure logging/metrics;
   - generated Kafka adapter: poller supervision, single-deadline read-only readiness, callback ack metric/reasons;
   - generated contract verifier: real-broker exact-one observation window;
   - templates/config: Compose internal healthcheck + explicit topic provisioning, logging endpoint redaction, docs;
   - factory tests/mutations + G5 required nodes + ratchet lessons.
4. Run deterministic verification (`make check`), ratchet (`make ratchet`), offline eval (`make eval`), published scan (`make scan-published`), broker-backed integration/mutation test, and parallel independent reviews by direction (concurrency/reliability, security/resource boundaries, verification/test quality, architecture/maintainability, acceptance methodology) with isolated contexts.
5. Primary verification, deduplication, remediation disposition, evidence publication, Draft PR; no merge without owner approval.

## Non-goals / constraints honored

- No generated workspace manual edits; all changes are in generator/templates/verifier/owning layers.
- No PingPong-specific branches in generic factory; all behavior derived from spec/events/output topics.
- No weakened gates, no increased token budgets, no exactly-once claim without broker mechanism.
- No production integration of review reuse; research-only PoC.
- No claim of measured review/adjudication monetary cost without approved catalog.
