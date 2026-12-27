# Live model runs — PingPong

Sanitized evidence for three successful live-mode PingPong runs on OpenCode Go models
(2026-12-27, after the verifier, contract-test and gate hardening changes). Each run
passed all gates G1–G9 with zero manual edits.

The committed files are copies of `report.json`, `report.md`, `metrics.json`,
`metrics.prom` and `trace.jsonl` from each run. Machine paths and credentials are
removed by the publication sanitizer; the copied tree passes `scripts/scan_published.py`.
Raw `runs/` stays local and gitignored. The 2026-12-26 baseline evidence is preserved
under `archive/2026-12-26/`.

## Summary

| Model | Model ID | Run ID | Overall | Gates | Manual edits | Wall clock | Model calls | Input tokens | Output tokens | Total tokens | Repairs | Schema retries | Unit / integration tests |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| DeepSeek V4.1 Flash | `deepseek-v4.1-flash` | `20261227T152343Z-pingpong-fa4946` | pass | G1–G9 pass | 0 | 551.6s (9.2 min) | 44 | 955,888 | 72,568 | 1,028,456 | 2 | 0 | 62 / 2 |
| Hy4.1 Flash | `hy4-flash` | `20261227T153256Z-pingpong-e787ee` | pass | G1–G9 pass | 0 | 270.6s (4.5 min) | 26 | 446,559 | 21,562 | 468,121 | 1 | 0 | 18 / 2 |
| Muse Ember 1.1 | `muse-ember-1.1` | `20261227T151945Z-pingpong-b1ad02` | pass | G1–G9 pass | 0 | 171.8s (2.9 min) | 15 | 172,425 | 24,108 | 196,533 | 1 | 0 | 21 / 2 |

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
- DeepSeek V4.1 Flash: the first attempt was rejected at `spec_gate` by the semantic
  review (`semantic_incomplete`: `events[0].key: ping_id` is not a top-level schema
  property; the value lives at `data.ping_id`). The passing run needed two repair cycles
  and zero schema retries; G3/G4/G5 passed on attempt 2.
- Hy4.1 Flash: the first attempt failed during `verifier_repair` with
  `protected_file_violation` after it tried to modify the protected template file
  `src/pingpong/adapters/inbound/http.py` (two repair attempts). The passing run needed
  one repair cycle and zero schema retries; G3/G4/G5 passed on attempt 1.
- Muse Ember 1.1 passed on its first attempt with one repair cycle and zero schema
  retries; G3/G4/G5 passed on attempt 1.
- The failed attempts are recorded in [`summary.json`](summary.json) `failed_attempts`
  and were not published as passing run snapshots.
- The code review of the 2026-12-26 baseline Muse Ember 1.1 PingPong workspace is in
  [`REVIEW.md`](REVIEW.md).

## Stage call distribution

| Model | spec_gate | planner | builder | verifier_repair |
| --- | ---: | ---: | ---: | ---: |
| DeepSeek V4.1 Flash | 1 | 1 | 33 | 9 |
| Hy4.1 Flash | 1 | 1 | 20 | 4 |
| Muse Ember 1.1 | 1 | 1 | 10 | 3 |
