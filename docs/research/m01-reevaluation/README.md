# M01 Parallel Live Re-evaluation

This directory records the post-remediation parallel live re-evaluation of the three budget OpenCode Go models on the PingPong fixture, using factory Git SHA `a0bbe78db08181f44c2cc524843445c4880f2411`.

- **Experiment ID:** `m01-reeval-20261228T184345Z`
- **Full report:** [SUMMARY.md](SUMMARY.md)
- **Machine-readable report:** [report.json](report.json)
- **Limitations:** [LIMITATIONS.md](LIMITATIONS.md)
- **Manifest:** [experiment-manifest.json](experiment-manifest.json) · [experiment-manifest.md](experiment-manifest.md)
- **Original M01 baseline (unchanged):** [../m01/SUMMARY.md](../m01/SUMMARY.md), [../m01/reviews/S1.md](../m01/reviews/S1.md), [../m01/reviews/S2.md](../m01/reviews/S2.md), [../m01/reviews/S3.md](../m01/reviews/S3.md)

## Result at a glance

- **Parallel execution:** 3 independent live attempts ran concurrently; peak concurrency 3; 3-way overlap 220 s; total makespan 436 s; all reached terminal `completed` with G1–G9 pass.
- **Generation:** 3/3 G1–G9 pass; zero manual edits; one repair cycle (Hy4.1 Flash) and one schema retry (DeepSeek V4.1 Flash); no failed attempts.
- **Independent blinded review:** DeepSeek V4.1 Flash 1214 (**7.0 Accepted**), Hy4.1 Flash (**7.2 Accepted**), Muse Ember 1.1 (**6.8 Rejected**, one High finding). Acceptance rate among reviewed services: **2/3**; among all generation attempts: **2/3** (kept separate by definition).
- **Economics (generation-only, estimated):** total `$0.078778409` for all attempts; Cost per Attempt `$0.026259470`; Cost per Successful Run `$0.026259470`; **Cost per Accepted Service `$0.039389204`**; Failed Attempt Cost `$0.0`; Repair Overhead 1.268%; Retry Overhead 0.269%. Actual charges and reviewer monetary cost are unavailable; see [economic-report.md](economic-report.md).
- **Before/after:** M01 baseline 0/3 Accepted, 6 High manifestations, mean 6.33 → after 2/3 Accepted, 1 High manifestation (same shared risk Medium in the other two reviews), mean 7.00. See [before-after.md](before-after.md) for every original failure class and new findings.
- **Key caution:** the same protected generator code has a worker-pool/probe-starvation risk rated High by the Muse reviewer and Medium by the other two reviewers; single-reviewer severity classification is a material limitation and a second-opinion review is a next step.

## Artifacts

| Artifact | JSON | Markdown |
| --- | --- | --- |
| Experiment manifest | [JSON](experiment-manifest.json) | [MD](experiment-manifest.md) |
| Execution timeline | [JSON](execution-timeline.json) | [MD](execution-timeline.md) |
| Per-run summaries | [JSON](per-run-summaries.json) | [MD](per-run-summaries.md) |
| Infrastructure resources | [JSON](infrastructure-report.json) | [MD](infrastructure-report.md) |
| Run isolation | [JSON](isolation-report.json) | [MD](isolation-report.md) |
| Economics | [JSON](economic-report.json) | [MD](economic-report.md) |
| Failure registry | [JSON](failure-registry.json) | [MD](failure-registry.md) |
| Before / after | [JSON](before-after.json) | [MD](before-after.md) |
| Acceptance records | [JSON](acceptance-records.json) | [MD](acceptance-records.md) |
| Consolidated report | [JSON](report.json) | [SUMMARY.md](SUMMARY.md) |

### Anonymized independent reviews

The reviewer contexts received only anonymous workspace copies, the PingPong spec/contracts and the unchanged rubric; labels were unblinded in the summary only after verdicts were fixed. Reviews include an appended primary-verification section.

- [R1 — DeepSeek V4.1 Flash 1214 — 7.0 Accepted](reviews/R1.md)
- [R2 — Muse Ember 1.1 — 6.8 Rejected (one High)](reviews/R2.md)
- [R3 — Hy4.1 Flash — 7.2 Accepted](reviews/R3.md)

Machine-readable acceptance input for the economics tooling is stored outside committed pipeline defaults at the gitignored path `runs/m01-reeval-acceptance.json`; original `runs/m01-acceptance.json` and M01 verdicts remain unchanged.

## Retained evidence

- VM raw runs: `/srv/factory/runs/<run_id>/` (retained on the dedicated Docker VM; included in local gitignored `runs/<run_id>/` copies).
- Published sanitized live-run evidence: [docs/live-runs/m01-reevaluation/](../../live-runs/m01-reevaluation/) and [docs/live-runs/economics/2026-12-28-m01-reevaluation.md](../../live-runs/economics/2026-12-28-m01-reevaluation.md).
- Workspace snapshots are not committed; their reviewed digests are bound in [acceptance-records.json](acceptance-records.json).

## Status vocabulary

- **Remediation implementation complete** — factory changes and executable enforcement are present at the frozen SHA.
- **Deterministic verification passed** — unchanged remediation verification evidence passed in the frozen source tree.
- **Live re-evaluation completed** — all three paid attempts ran in parallel and reached terminal status; usage, cost estimates, infrastructure telemetry, isolation and cleanup evidence are retained.
- **Independent review completed** — blinded reviews and primary blocker verification are recorded; M01 baseline verdicts remain unchanged.
- **Quality acceptance established for this series** — 2/3 services met the frozen research rubric; this is not production readiness and is subject to the limitations in [LIMITATIONS.md](LIMITATIONS.md).
