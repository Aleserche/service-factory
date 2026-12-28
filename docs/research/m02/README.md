# M02 — Acceptance Reliability & Verification Engineering

Branch: `m02-acceptance-reliability` (Draft PR; no merge without owner approval).
Historical M01 evidence and verdicts remain unchanged.

- **Original M01 re-evaluation verdicts:** 2/3 Accepted (R1 7.0, R2 6.8 Rejected, R3 7.2) — historical record only.
- **M02 adjudicated verdicts (same rubric v1, documented context):** 0/3 Accepted (all three carry adjudicated High NEW-01 worker-pool/probe starvation). Original and adjudicated records are published separately.
- **Rubric:** M01 v1 frozen; M02 v2.0.1 calibration added (v2.0.0 responses; v2.0.1 clarifies special-classification confidence) (threshold unchanged).
- **Live generation in M02:** none.

## Document index

| Document | Purpose |
| --- | --- |
| [RESEARCH_PLAN.md](RESEARCH_PLAN.md) | M02 workstreams, isolation, dependency order, non-goals |
| [ADJUDICATION_REPORT.md](ADJUDICATION_REPORT.md) | Independent 3-reviewer severity adjudication of worker-pool finding; evidence synthesis; result High |
| [ADJUDICATED_ACCEPTANCE_RECORDS.md](ADJUDICATED_ACCEPTANCE_RECORDS.md) / [.json](ADJUDICATED_ACCEPTANCE_RECORDS.json) | Separate adjudicated records per service; historical untouched; restated economics |
| [adjudication/](adjudication/) | Verbatim independent reviewer reports A1–A3, frozen rubric copy, assumptions |
| [RUBRIC_V2.md](RUBRIC_V2.md) | Versioned severity/evidence/adjudication rubric (v2.0.1) |
| [CALIBRATION_REPORT.md](CALIBRATION_REPORT.md) | Rubric calibration fixtures, independent agreement and Cohen's kappa evidence |
| [calibration/](calibration/) | Fixtures, reviewer JSON responses, agreement JSON |
| [FINDINGS_AND_RCA.md](FINDINGS_AND_RCA.md) | Consolidated deduplicated registry NEW-01…09 + M01-F05, root causes, gate escapes, enforcement |
| [workstreams/WORKSTREAM_B_RCA.md](workstreams/WORKSTREAM_B_RCA.md) | Full field-by-field Workstream B RCA with shared digests |
| [BEHAVIORAL_REPRODUCTION.md](BEHAVIORAL_REPRODUCTION.md) | Pre-fix deterministic reproduction and post-fix behavior verification |
| [reproduction/](reproduction/) | Pre-fix script/output evidence |
| [REMEDIATION_PLAN.md](REMEDIATION_PLAN.md) | Minimal factory fixes by owning layer and rejected alternatives |
| [ENFORCEMENT.md](ENFORCEMENT.md) | Enforcement symbols, G5 required nodes, ratchet lesson mapping |
| [MUTATION_EVIDENCE.md](MUTATION_EVIDENCE.md) | Targeted mutation results incl. broker-backed M01-F05 mutations |
| [workstreams/REVIEW_REUSE_ADR.md](workstreams/REVIEW_REUSE_ADR.md) | Review deduplication ADR (research only; no production auto-integration) |
| [workstreams/REVIEW_REUSE_THREAT_MODEL.md](workstreams/REVIEW_REUSE_THREAT_MODEL.md) | Review reuse threat model and negative scenarios |
| [POC_EVIDENCE.md](POC_EVIDENCE.md) | Deterministic review-reuse PoC results |
| [ACCEPTANCE_ECONOMICS_METHODOLOGY.md](ACCEPTANCE_ECONOMICS_METHODOLOGY.md) / [workstreams/ACCEPTANCE_ECONOMICS.md](workstreams/ACCEPTANCE_ECONOMICS.md) | Acceptance economics methodology and M01/M02 usage accounting |
| [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) | Residual risks, proof boundaries, unavailable costs |
| [NEXT_EXPERIMENT_PROTOCOL.md](NEXT_EXPERIMENT_PROTOCOL.md) | Prepared next controlled benchmark protocol (not executed) |
| [INDEPENDENT_REVIEW.md](INDEPENDENT_REVIEW.md) | Parallel independent review disposition |
| [VERIFICATION.md](VERIFICATION.md) | Commands, exit codes, environment, results |
