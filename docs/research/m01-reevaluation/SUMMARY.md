# M01 Parallel Live Re-evaluation — Summary

- **Experiment ID:** `m01-reeval-20261228T184345Z`
- **Factory Git SHA:** `a0bbe78db08181f44c2cc524843445c4880f2411` (frozen; code/prompts/templates/gates/ratchet/config unchanged across the series)
- **Manifest:** [experiment-manifest.json](experiment-manifest.json) · [experiment-manifest.md](experiment-manifest.md)
- **Acceptance rubric:** unchanged [M01 rubric](../m01/RUBRIC.md), SHA-256 `sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f`
- **Original M01 baseline:** unchanged; its 3 services remain **Rejected** (`0/3 Accepted`)

## Status

| Stage | Status |
| --- | --- |
| Remediation implementation | complete |
| Deterministic verification | passed (remediation evidence unchanged; no factory code changed in this experiment) |
| Live re-evaluation | **completed**: 3/3 attempts ran in parallel on the dedicated Docker VM and reached terminal `completed` with G1–G9 pass |
| Independent blinded review | **completed**: 3/3 successful services reviewed in parallel fresh contexts, verdicts fixed before mapping was published |
| Quality acceptance | **2/3 services Accepted** under the frozen rule; 1/3 Rejected; research evidence only, not production certification |
| Acceptance pipeline cost | **unavailable** for total pipeline because independent review monetary cost is unavailable; generation-only estimated cost is available |

## Research questions and findings

1. **Are the systemic shared-generator High defects from M01 eliminated?**
   - **Yes at the generator level for the two M01 High classes.** Every live snapshot contains the remediated per-record Kafka delivery state machine, shared callback poll loop, bounded per-record wait and shutdown-only flush, plus bounded HTTP route/method/status labels. Deterministic remediation mutation tests already demonstrated sensitivity to reversion; the independent reviewers did not reproduce producer-wide delivery acknowledgement or unbounded metric cardinality in any of the three services.
   - **Residual and new shared-generator issues remain:** silent poller death, blocking synchronous publish and probes competing for one worker pool, missing pre-parse request byte limit, multi-call readiness timeout budget and side-effect topic creation, late-acknowledgement metric undercount / undifferentiated 503 logging, OpenAPI metadata/test-oracle residual, Compose Kafka health listener issue, and native Kafka client endpoint logging. The old M01-F05 broker duplicate-detection test gap is still reproduced.

2. **Can budget models generate Accepted Services after remediation?**
   - **Two of three services met the unchanged M01 acceptance rule:** DeepSeek V4.1 Flash 1214 **7.0 Accepted** and Hy4.1 Flash **7.2 Accepted**. Muse Ember 1.1 scored **6.8 Rejected** and also carried one **High** finding (worker-pool/probe starvation).
   - All three attempts produced services that passed G1–G9 with zero manual edits. G1–G9 pass is not equivalent to Accepted Service.
   - **Important limitation:** the same shared protected code contains the worker-pool/probe-starvation risk; R2 (Muse) rated it **High**, while R1 (DeepSeek) and R3 (Hy4) rated it **Medium**. With one reviewer per service this severity disagreement is a material inter-rater limitation; the two Accepted verdicts depend on that single-reviewer classification and should receive a second-opinion review before being treated as production quality.

3. **How do parallel runs behave?**
   - All three runs were launched concurrently (wrapper launch `18:44:00Z`; all runs started `18:44:03Z`). Peak concurrency was **3**. Three-way runtime overlap was **220 s**; two-or-more overlap was **434 s**; total makespan was **436 s** (`18:44:03Z`–`18:51:19Z`), orchestration span `439 s`.
   - Isolation was confirmed: unique run IDs, workspaces, SQLite state, approval records, evidence/economic/tool ledgers, traces, Compose projects (`sf-pingpong-<unique-hash>`), images, containers, networks, volumes, host ports, testcontainers Kafka/Ryuk resources and temporary directories. Post-run cleanup left only the pre-existing monitoring containers/network; no leftover run containers, networks, volumes or Compose projects.
   - No OOM, no provider rate-limit/error events, and no CPU/memory/disk saturation occurred. Node CPU peaked at ~39.3% of 4 vCPUs, memory used peaked at ~22% of 8 GiB, and disk I/O-time peaked at ~20.9%. Gate evidence shows 14 s of ≥2 concurrent gate operations (peak 3), but no gate failed from contention; a controlled serial/parallel benchmark is still needed to isolate any parallelism effect.

## Generation and execution results

| Model | Model ID | Run ID | Terminal | G1–G9 | External wall | Active wall | Physical requests | Input / output | Cached input | Reasoning | CAF | Cache hit | Repairs | Schema retries | Estimated cost | Review | Verdict |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Muse Ember 1.1 | `muse-ember-1.1` | `20261228T184403Z-pingpong-210c82` | completed | 9/9 | 220.0 s | 138.516 s | 15 | 309,701 / 27,956 | 264,816 | 20,776 | 7.758 | 85.51% | 0 | 0 | $0.013456 | 6.8 | **Rejected** |
| Hy4.1 Flash | `hy4-flash` | `20261228T184403Z-pingpong-60924b` | completed | 9/9 | 434.0 s | 408.191 s | 44 | 1,417,462 / 38,063 | 1,350,912 | 19,202 | 24.450 | 95.30% | 1 | 0 | $0.019407 | 7.2 | **Accepted** |
| DeepSeek V4.1 Flash 1214 | `deepseek-v4.1-flash` | `20261228T184403Z-pingpong-9ceec0` | completed | 9/9 | 436.0 s | 368.313 s | 24 | 737,264 / 58,637 | 679,296 | 39,605 | 14.614 | 92.14% | 0 | 1 | $0.045915 | 7.0 | **Accepted** |

All usage counts are measured provider-reported usage; costs are tariff-estimated from the frozen `config/pricing.json` catalog (`2026-12-28` off-peak base rates), not actual billed charges. Total physical requests = 83/83 successful. Cache hit ratio above is per-run cached/input; aggregate cached/input = 93.13%. CAF uses the `char_div_4_v1` proxy (`estimated`).

## Independent blinded review

- Reviewers: three fresh, context-isolated `final-reviewer` subagents (`openai/gpt-6.2-sol`, different model family from all implementers), run in parallel. Each received only its anonymous workspace snapshot, the unchanged PingPong spec/contracts and the unchanged rubric. Reviewer tool-call audit confirmed paths stayed within the assigned anonymous input, shared spec/rubric and report path; no repository, runs store, VM state, mapping, other reviews or cost/model identity was accessed.
- Reviewer sessions ran `18:52:51Z`–`18:55:13Z` (parallel wall-clock 141.753 s). Measured reviewer tokens: input 230,807, output 14,102, reasoning 3,223, cache read 1,414,693; session-reported cost `$0.0` (not treated as actual charge; no approved reviewer tariff exists in the catalog).
- Primary verification recomputed every dimension mean, checked all finding citations resolve within each snapshot, and confirmed R2's High finding against source. No reviewer verdict was altered before unblinding.

| Label | Model | Run ID | Snapshot digest (reviewed) | Overall | Critical / High findings | Reviewer verdict | Final verdict |
| --- | --- | --- | --- | ---: | ---: | --- | --- |
| R1 | DeepSeek V4.1 Flash 1214 | `20261228T184403Z-pingpong-9ceec0` | `sha256:c63dfc8beb53adfc474c94a51e0201fae95c362ca1a42b15b7fa75471b585182` | 7.0 | 0 / 0 | Accepted | **Accepted** |
| R2 | Muse Ember 1.1 | `20261228T184403Z-pingpong-210c82` | `sha256:5d44aebb6cae4be6fe6625fc6e89b21de9e2efe59cafa12405b5328014f21358` | 6.8 | 0 / 1 | Rejected | **Rejected** |
| R3 | Hy4.1 Flash | `20261228T184403Z-pingpong-60924b` | `sha256:3fe19ce79672b44fa1a582db9ef38839c9640277aa5a9b8a21ea851e272e86fd` | 7.2 | 0 / 0 | Accepted | **Accepted** |

Reviews: [R1](reviews/R1.md) · [R2](reviews/R2.md) · [R3](reviews/R3.md). Acceptance records: [acceptance-records.json](acceptance-records.json) / [acceptance-records.md](acceptance-records.md).

**R2 High finding (confirmed):** synchronous `POST /ping` blocks up to 10 s waiting for Kafka delivery while `liveness`, `readiness` and `metrics` are also synchronous routes in the same framework worker pool; Kubernetes probe timeouts are 3 s. Under enough concurrent publishes during a broker stall, probes can queue. The same shared protected code exists in R1/R3, where reviewers classified it Medium.

## Economics

Full detail: [economic-report.json](economic-report.json) · [economic-report.md](economic-report.md). Cohort report: [docs/live-runs/economics/2026-12-28-m01-reevaluation.md](../../live-runs/economics/2026-12-28-m01-reevaluation.md).

| Metric | Value | Basis / coverage |
| --- | ---: | --- |
| Generation-only total (all attempts) | $0.078778409 | estimated; 3/3 attempts, 83/83 requests complete coverage |
| Cost per Attempt | $0.026259470 | estimated; 3 attempts |
| Cost per Successful Run | $0.026259470 | estimated; 3 successful runs |
| **Cost per Accepted Service (generation-only)** | **$0.039389204** | estimated; all 3 generation attempts / 2 accepted services (no failed attempts) |
| Gate Pass Rate | 3/3 = 1.000 | all attempts passed G1–G9 |
| Acceptance Rate (reviewed services) | 2/3 = 0.667 | reported separately from attempts |
| Acceptance Rate (all generation attempts) | 2/3 = 0.667 | same denominator here only because 3/3 attempts succeeded and were reviewed |
| Time per Successful Service | 305.007 s | active wall-clock sum / 3 |
| Time per Accepted Service | 457.510 s active-sum; 218.000 s parallel-makespan | both definitions shown |
| Failed Attempt Cost | $0.000000 | 0 failed attempts |
| Repair Overhead | $0.000999022 (1.268%) | 1 repair cycle on Hy4.1 Flash |
| Retry Overhead | $0.000212220 (0.269%) | 1 schema retry on DeepSeek V4.1 Flash |
| CAF (mean across runs) | 15.607 | estimated proxy; per-run 7.758 / 24.450 / 14.614 |
| Cache Hit Ratio | 93.13% cached/input | measured; per-run 85.51% / 95.30% / 92.14% |
| Total Experiment Makespan | 436.0 s | 3 concurrent runs |
| Independent review monetary cost | **unavailable** | measured tokens/time available; session cost $0.0; no approved tariff; actual charge unavailable |
| Total acceptance pipeline monetary cost | **unavailable** | generation-only estimated subtotal $0.078778409; review monetary cost unavailable |

## Before / after

Full comparison: [before-after.json](before-after.json) / [before-after.md](before-after.md).

| Metric | Before (M01) | After (re-evaluation) |
| --- | --- | --- |
| Accepted services | 0/3 | **2/3** |
| High finding manifestations | 6 | **1** (R2; same shared risk Medium in R1/R3) |
| Mean quality score | 6.33 | **7.00** |
| Gate pass rate | 3/3 reviewed services | **3/3 reviewed services** (also 3/3 attempts) |
| Cost per Accepted Service | Unavailable | **$0.039389 estimated generation-only**; total pipeline unavailable |

All 13 original M01 failure classes are compared individually in [before-after.md](before-after.md): 12 are **Confirmed fixed** with generated-artifact and/or deterministic-test evidence; **M01-F05** (`delivery-and-contract-tests-too-weak`) is **Reproduced (residual)** because the real-broker test still stops at the first matching record and the exactly-one assertion is only on a fake enqueue list. Nine new/ residual review finding classes are recorded (NEW-01…NEW-09), including shared generator risks and two model-specific low findings. Absence of a finding in a review is not treated as proof of a fix.

## Evidence index

- [experiment-manifest.json](experiment-manifest.json) / [.md](experiment-manifest.md)
- [execution-timeline.json](execution-timeline.json) / [.md](execution-timeline.md)
- [per-run-summaries.json](per-run-summaries.json) / [.md](per-run-summaries.md)
- [infrastructure-report.json](infrastructure-report.json) / [.md](infrastructure-report.md)
- [isolation-report.json](isolation-report.json) / [.md](isolation-report.md)
- [economic-report.json](economic-report.json) / [.md](economic-report.md)
- [failure-registry.json](failure-registry.json) / [.md](failure-registry.md)
- [before-after.json](before-after.json) / [.md](before-after.md)
- [acceptance-records.json](acceptance-records.json) / [.md](acceptance-records.md)
- [reviews/R1.md](reviews/R1.md), [reviews/R2.md](reviews/R2.md), [reviews/R3.md](reviews/R3.md)
- [report.json](report.json) — consolidated machine-readable record
- [LIMITATIONS.md](LIMITATIONS.md)
- Live-run evidence: `docs/live-runs/m01-reevaluation/`
- Raw VM run directories remain under `/srv/factory/runs/<run_id>/`; local copies are in gitignored `runs/<run_id>/`; reviewed workspace snapshot digests are in [acceptance-records.json](acceptance-records.json).

## Final conclusions

- The remediation prevented the two M01 shared-generator High defects from recurring in live generation and moved mean independent quality from 6.33 to 7.00, with 2/3 services Accepted under the frozen rubric.
- However, the series exposes a new shared-generator availability risk (worker-pool/probe starvation) whose severity was split between High and Medium across blind reviewers, plus several shared Medium residual/new defects and the residual M01-F05 broker duplicate-test gap. G1–G9 pass rates remained 3/3 and are not a substitute for acceptance.
- Budget-model economics for this single parallel series: estimated generation-only cost $0.078778409, $0.026259 per attempt/successful run, $0.039389 per accepted service; actual billing and review monetary cost remain unavailable.
- Parallel execution was operationally safe on the dedicated 4-vCPU/8-GiB VM for this series, with full isolation and no blocking contention/OOM, but this is one attempt per model and not a controlled parallelism effect study.
- **Next step:** create deterministic M02 lessons/enforcement for the new shared generator findings, close the residual M01-F05 observation gap, obtain second-opinion inter-rater review on the severity disagreement, and run a predeclared controlled serial/parallel repeated benchmark with billing capture. Do not treat the two Accepted verdicts as production readiness.
