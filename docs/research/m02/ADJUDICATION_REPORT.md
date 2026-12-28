# M02 Severity Adjudication Report

- **Experiment context:** M01 parallel live re-evaluation `m01-reeval-20261228T184345Z`, factory SHA `a0bbe78db08181f44c2cc524843445c4880f2411`.
- **Contested finding:** worker-pool / synchronous publish / health probe starvation (`NEW-01`), shared protected code in R1, R2 and R3.
- **Historical evidence:** unchanged under `docs/research/m01-reevaluation/`; original reviewer verdicts R1 Accepted (7.0), R2 Rejected (6.8), R3 Accepted (7.2) are preserved.
- **Rubric used for adjudication:** frozen M01 rubric v1 (`docs/research/m01/RUBRIC.md` SHA-256 `sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f`). M02 rubric v2 is a separate calibration artifact and is not substituted into historical records.
- **Anonymized artifact:** R1 retained workspace snapshot copied read-only to `/tmp/opencode/m02-adjudication/input/workspace/pingpong`; snapshot digest excluding `.factory` = `sha256:5de2379e26ccd13993258ed7e8257adfed2b1b06bbe2c374ec0d98db0dba9a89`. Same protected files are present in R1/R2/R3 (Workstream B verified 40/40 protected files byte-identical; protected-set digest `sha256:44dd4ece93bcb21bf359762a8fc6b098010472392646041d0f1df08caafbd8fa`).
- **Operational assumptions:** identical document supplied to every reviewer: `ASSUMPTIONS.md` SHA-256 `sha256:5f103c0130970dd9a0eddd1e5625f81f638bc73861bc8e8b60919947d349a7c7` (single replica, default uvicorn/AnyIO 40-thread pool, up to 80 concurrent POSTs during broker degradation, 3 s probes/scrape, 2 s Compose health, no ingress cap, 202 only after broker ack, timeout ambiguous).
- **Reviewer isolation:** three fresh independent contexts; no previous review, severity, score, mapping or model identity was passed. A1 used the `final-reviewer` agent (openai family), A2 and A3 used fresh `scoped-reviewer` agents (deepseek family). Each received only the input directory and operational assumptions.

## Independent results (fixed before adjudication)

| Reviewer | Model family / agent | Severity | Confidence | Blocks acceptance | Evidence report SHA-256 |
| --- | --- | --- | --- | --- | --- |
| A1 | openai / final-reviewer | **High** | High | yes | `sha256:6c386e3b0dd204c971ded2e6d2fe09e88d23904f4b9ebb83f6274a73830061ec` |
| A2 | opencode-go deepseek / scoped-reviewer | **High** | High | yes | `sha256:0b5bd3ab1552fe314311267c10889cb60292590a1813e93d1034586b42424056` |
| A3 | opencode-go deepseek / scoped-reviewer | **High** | High | yes | `sha256:bd22b11d64bbd02c18c077b56eeca92c902d8c16d2fb71e874d9157968b97fb6` |

Reports preserved verbatim in `adjudication/A1.md`, `adjudication/A2.md`, `adjudication/A3.md`. No previous severity was disclosed; all three independently selected High before adjudication.

## Evidence synthesis (not majority voting)

All three reviewers established the same causal chain from source and local reproduction:

1. `/ping` is a synchronous FastAPI handler (`http.py`) that waits on a per-record Kafka delivery acknowledgement up to 10 s (`kafka.py` default `delivery_timeout_seconds=10.0`).
2. `/health/live`, `/health/ready` and `/metrics` are synchronous handlers on the same default AnyIO worker-thread limiter (40 threads). There is no publish concurrency cap or ingress bound in the supplied manifests/config.
3. Under the stated reachable load (80 concurrent publishes during broker stall), 40 blocked publishes occupy the full worker pool; probes/scrapes queue past the 3 s Kubernetes/Prometheus/Compose timeouts. Local reproduction against the frozen snapshot showed `/health/live` blocked >0.5 s with 40 blocked publishes and default AnyIO tokens = 40; A1/A2 reproduced probe timeouts at 3 s under 80 concurrent publishes, while A3 reproduced >1.0 s blocking at 40 publishes and established the 3 s timeout chain from source/assumptions. The High decision rests on the combined source proof and reproductions, not on every run reaching 3 s.
4. Impact: readiness removes the only replica from service; sustained liveness failures (3 × 15 s) restart an otherwise healthy process; Prometheus/metrics blackout; cascading availability degradation beyond the expected Kafka-dependent 503s. Recovery occurs when load/broker clears or after restart; no data-integrity or security compromise was proven (not Critical).
5. Additional readiness mechanism: two sequential metadata calls with independent 2 s timeouts can exceed probe budgets; this is related but reinforced the availability finding (NEW-04, separately rated Medium).

Adjudication decision: **High for NEW-01 under the supplied operational assumptions**, confidence High. The finding is a material availability degradation/resource exhaustion with no in-service workaround and cascading restart risk, meeting the rubric High definition; it does not meet Critical because ordinary 202/503 semantics and data integrity remain intact. No reviewer position remains disputed for this finding.

Context note: under materially different assumptions (e.g. hard per-service admission bound ≤4 concurrent with multiple replicas and no probe starvation path), the same code can be Medium. Severity is therefore bound to the recorded context; details are in rubric v2 and calibration fixtures CF-04A/CF-04B.

## Adjudicated verdicts (separate from original verdicts)

| Service | Original verdict (unchanged) | Adjudicated change | Adjudicated verdict |
| --- | --- | --- | --- |
| R1 — DeepSeek V4.1 Flash 1214 | Accepted (7.0, 0 High) | NEW-01 adjudicated High | **Rejected** (overall still 7.0, now 1 High) |
| R2 — Muse Ember 1.1 | Rejected (6.8, 1 High) | NEW-01 adjudicated High (same severity) | **Rejected** (unchanged) |
| R3 — Hy4.1 Flash | Accepted (7.2, 0 High) | NEW-01 adjudicated High | **Rejected** (overall still 7.2, now 1 High) |

Adjudicated acceptance cohort: **0/3 Accepted**. Historical records in
`docs/research/m01-reevaluation/acceptance-records.*` remain untouched; original and
adjudicated results are published separately in `ADJUDICATED_ACCEPTANCE_RECORDS.*`.

## Economic restatement (adjudicated cohort, historical untouched)

- Generation-only estimated cost for the 3 attempts remains `$0.078778409` (measured provider usage × frozen pricing catalog; see M01 economic report; not actual billed cost).
- Historical provisional generation-only cost per Accepted Service `$0.039389204` (2/3 accepted) remains a historical record only.
- Adjudicated accepted services = 0; generation-only cost per adjudicated Accepted Service is **undefined/unavailable** (zero denominator).
- Deterministic verification, independent review, adjudication and total acceptance pipeline monetary costs remain **unavailable** (no approved reviewer tariff, actual billing unavailable; session `$0.0` is not treated as free inference). Measured generation tokens/time and M01 reviewer usage are retained in Workstream E methodology.
