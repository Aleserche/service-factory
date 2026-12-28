# M01 parallel live re-evaluation — live-run evidence

Post-remediation parallel live-run artifacts for the PingPong fixture (experiment `m01-reeval-20261228T184345Z`, factory SHA `a0bbe78db08181f44c2cc524843445c4880f2411`). Each model directory contains sanitized copies of `report.json`, `report.md`, `metrics.json`, `metrics.prom`, `trace.jsonl` and `economics.json` from the retained VM run store.

| Model | Run ID | Gates | Score | Verdict | Estimated generation cost |
| --- | --- | --- | ---: | --- | ---: |
| DeepSeek V4.1 Flash 1214 | `20261228T184403Z-pingpong-9ceec0` | 9/9 | 7.0 | Accepted | $0.045915288 |
| Hy4.1 Flash | `20261228T184403Z-pingpong-60924b` | 9/9 | 7.2 | Accepted | $0.019406939 |
| Muse Ember 1.1 | `20261228T184403Z-pingpong-210c82` | 9/9 | 6.8 | Rejected | $0.013456182 |

Research report and acceptance records: [docs/research/m01-reevaluation/](../../research/m01-reevaluation/README.md). Machine-readable series summary: [summary.json](summary.json). This is a separate series from the historical/pre-remediation 2026-12-28 live-run evidence in the parent directory; original M01 verdicts remain Rejected.
