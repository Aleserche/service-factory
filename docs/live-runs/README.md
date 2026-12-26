# Live model runs — PingPong

Sanitized evidence for three successful live-mode PingPong runs on OpenCode Go models
(2026-12-26). Each run passed all gates G1–G9 with zero manual edits.

The committed files are copies of `report.json`, `report.md`, `metrics.json`,
`metrics.prom` and `trace.jsonl` from each run. Machine paths and credentials are
removed by the publication sanitizer; the copied tree passes `scripts/scan_published.py`.
Raw `runs/` stays local and gitignored.

## Summary

| Model | Model ID | Run ID | Overall | Gates | Manual edits | Wall clock | Model calls | Input tokens | Output tokens | Total tokens | Repairs | Schema retries | Unit / integration tests |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| DeepSeek V4.1 Flash | `deepseek-v4.1-flash` | `20261226T134541Z-pingpong-1eecf7` | pass | G1–G9 pass | 0 | 428.5s (7.1 min) | 34 | 522,638 | 57,405 | 580,043 | 1 | 3 | 40 / 1 |
| Hy4.1 Flash | `hy4-flash` | `20261226T154421Z-pingpong-33d004` | pass | G1–G9 pass | 0 | 280.5s (4.7 min) | 20 | 278,619 | 27,127 | 305,746 | 0 | 0 | 16 / 1 |
| Muse Ember 1.1 | `muse-ember-1.1` | `20261226T155854Z-pingpong-b2db6a` | pass | G1–G9 pass | 0 | 250.9s (4.2 min) | 34 | 544,364 | 59,024 | 603,388 | 1 | 0 | 41 / 1 |

Machine-readable copy of this table: [`summary.json`](summary.json).

## Per-run evidence

- **DeepSeek V4.1 Flash** (`deepseek-v4.1-flash`): [report](deepseek-v4.1-flash/report.md) ·
  [report.json](deepseek-v4.1-flash/report.json) ·
  [metrics.json](deepseek-v4.1-flash/metrics.json) ·
  [metrics.prom](deepseek-v4.1-flash/metrics.prom) ·
  [trace.jsonl](deepseek-v4.1-flash/trace.jsonl)
- **Hy4.1 Flash** (`hy4-flash`): [report](hy4-flash/report.md) ·
  [report.json](hy4-flash/report.json) ·
  [metrics.json](hy4-flash/metrics.json) ·
  [metrics.prom](hy4-flash/metrics.prom) ·
  [trace.jsonl](hy4-flash/trace.jsonl)
- **Muse Ember 1.1** (`muse-ember-1.1`): [report](muse-ember-1.1/report.md) ·
  [report.json](muse-ember-1.1/report.json) ·
  [metrics.json](muse-ember-1.1/metrics.json) ·
  [metrics.prom](muse-ember-1.1/metrics.prom) ·
  [trace.jsonl](muse-ember-1.1/trace.jsonl)

## Run notes

- Runs used live single-provider mode with `FACTORY_LLM_PROVIDER=opencode` and the model
  ID shown above. The OpenCode Go API key was supplied through the environment and is
  not part of any committed artifact.
- DeepSeek V4.1 Flash needed one repair cycle and three schema retries; G3/G4/G5 passed
  on attempt 1.
- Hy4.1 Flash passed all gates on attempt 0. Two earlier Hy4.1 Flash attempts failed
  before the output-budget/timeout and repair-prompt fixes; they are recorded in
  [`summary.json`](summary.json) `failed_attempts` and were not published as passing
  run snapshots.
- Muse Ember 1.1 needed one repair cycle and passed G3/G4/G5 on attempt 1.
- The code review of the generated Muse Ember 1.1 PingPong workspace is in
  [`REVIEW.md`](REVIEW.md).

## Stage call distribution

| Model | spec_gate | planner | builder | verifier_repair |
| --- | ---: | ---: | ---: | ---: |
| DeepSeek V4.1 Flash | 3 | 1 | 26 | 4 |
| Hy4.1 Flash | 1 | 1 | 18 | 0 |
| Muse Ember 1.1 | 1 | 1 | 23 | 9 |
