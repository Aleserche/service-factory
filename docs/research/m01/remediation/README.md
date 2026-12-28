# M01 Remediation — Index

This directory is the remediation record for the M01 quality baseline. The original
M01 artifacts and verdicts are intentionally unchanged:

- [M01 summary](../SUMMARY.md)
- [M01 rubric](../RUBRIC.md)
- [S1 review](../reviews/S1.md), [S2 review](../reviews/S2.md), [S3 review](../reviews/S3.md)

The three 2026-12-28 live-generated services remain **Rejected**. This remediation does
not retroactively re-score them and does not establish M01 quality acceptance.

| Document | Purpose |
| --- | --- |
| [FINDINGS.md](FINDINGS.md) | Consolidated, deduplicated findings registry with traceability |
| [ROOT_CAUSE.md](ROOT_CAUSE.md) | Root-cause analysis and gate-escape analysis |
| [REMEDIATION_PLAN.md](REMEDIATION_PLAN.md) | Minimal architecture-correct changes and rejected alternatives |
| [ENFORCEMENT.md](ENFORCEMENT.md) | Failure class to executable enforcement, tests and ratchet mapping |
| [REPRODUCTION.md](REPRODUCTION.md) | Deterministic reproduction and targeted mutation evidence |
| [BEFORE_AFTER.md](BEFORE_AFTER.md) | Original generator surfaces versus remediated surfaces |
| [VERIFICATION.md](VERIFICATION.md) | Commands, exit codes, environment, results and limitations |
| [INDEPENDENT_REVIEW.md](INDEPENDENT_REVIEW.md) | Independent review disposition and limitations |
| [LIMITATIONS.md](LIMITATIONS.md) | Residual and unverified risks |
| [LIVE_REEVALUATION_PROTOCOL.md](LIVE_REEVALUATION_PROTOCOL.md) | Prepared, not-executed live protocol |

Status vocabulary used here:

- **Remediation implementation complete** — factory changes and executable enforcement
  are present in the remediation branch.
- **Deterministic verification passed** — the deterministic checks recorded in
  `VERIFICATION.md` passed.
- **Live re-evaluation pending** — no new paid model calls were made.
- **Quality acceptance established** — not claimed; requires a new blinded review of
  live-generated services.
