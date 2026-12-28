# Live model runs — PingPong

Sanitized evidence for three successful live-mode PingPong runs on OpenCode Go models
(2026-12-28, run in parallel on the home-lab Docker VM with the live limits config and
planner identifier constraints). Each run passed all gates G1–G9 with zero manual edits.
These runs are the **pre-remediation M01 baseline**; their independent review and
remediation record are in [docs/research/m01/](../research/m01/SUMMARY.md), and their
Rejected verdicts remain unchanged.

A separate **post-remediation M01 parallel live re-evaluation** was run on the same date
against factory SHA `a0bbe78db08181f44c2cc524843445c4880f2411`: three concurrent attempts
passed G1–G9, two of three services were Accepted on independent blinded review (mean
quality 7.00 vs baseline 6.33), and generation-only estimated cost per accepted service
was `$0.039389`. Evidence is under [m01-reevaluation/](m01-reevaluation/README.md) with
the full report in [docs/research/m01-reevaluation/SUMMARY.md](../research/m01-reevaluation/SUMMARY.md).
The original verdicts and historical artifacts below are unchanged.

The committed files are copies of `report.json`, `report.md`, `metrics.json`,
`metrics.prom` and `trace.jsonl` from each run. Machine paths and credentials are
removed by the publication sanitizer; the copied tree passes `scripts/scan_published.py`.
Raw `runs/` stays local and gitignored. The 2026-12-27 reruns are preserved under
`archive/2026-12-27/`; the 2026-12-26 baseline evidence is preserved under
`archive/2026-12-26/`.

## Summary

| Model | Model ID | Run ID | Overall | Gates | Manual edits | Wall clock | Model calls | Input tokens | Output tokens | Total tokens | Repairs | Schema retries | Unit / integration tests |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| DeepSeek V4.1 Flash 1214 | `deepseek-v4.1-flash` | `20261228T072931Z-pingpong-d2892d` | pass | G1–G9 pass | 0 | 800.8s (13.3 min) | 52 | 1,531,031 | 94,644 | 1,625,675 | 1 | 0 | 59 / 2 |
| Hy4.1 Flash | `hy4-flash` | `20261228T073115Z-pingpong-f5182e` | pass | G1–G9 pass | 0 | 392.8s (6.5 min) | 34 | 597,799 | 35,285 | 633,084 | 1 | 0 | 16 / 2 |
| Muse Ember 1.1 | `muse-ember-1.1` | `20261228T070357Z-pingpong-ad2299` | pass | G1–G9 pass | 0 | 166.0s (2.8 min) | 31 | 475,222 | 28,358 | 503,580 | 1 | 0 | 20 / 2 |

Machine-readable copy of this table: [`summary.json`](summary.json), including the
failed attempts from the same 2026-12-28 series.

## Per-run evidence

- **DeepSeek V4.1 Flash 1214** (`deepseek-v4.1-flash`): [report](deepseek-v4.1-flash/report.md) ·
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

- Runs used live single-provider mode (`FACTORY_LLM_PROVIDER=opencode`) with the model
  IDs shown above, executed by the Docker VM runner (`scripts/factory_vm.py`) with the
  `config/factory.live.toml` limits and the semantic/planner output budget raised to
  32768 tokens. The OpenCode Go API key lived in the VM-only
  `/etc/factory/secrets.env` and is not part of any committed artifact.
- DeepSeek V4.1 Flash 1214: earlier attempts were rejected at G1 (semantic review
  flagged the HTTP 202/synchronous-publish wording; another run hit the old 8192-token
  reasoning cap and timed out), and a later attempt failed during `verifier_repair` with
  `protected_file_violation` after an overlong planner `use_case` produced E501 lines in
  protected generated files. After the live limits, output budget and planner identifier
  constraints were applied, the passing run needed one repair cycle and zero schema
  retries; G3/G4/G5 passed on attempt 1.
- Hy4.1 Flash: one attempt hit the old builder token limit, one was rejected at G1 by a
  false `unsupported_feature` semantic finding, and one failed with the same protected
  file E501 violation before the planner identifier fix. The passing run needed one
  repair cycle and zero schema retries; G3/G4/G5 passed on attempt 1.
- Muse Ember 1.1: two earlier attempts returned HTTP 403 for this model while other
  models worked; after access was restored, the run passed with one repair cycle and
  zero schema retries; G3/G4/G5 passed on attempt 1.
- The failed attempts are recorded in [`summary.json`](summary.json) `failed_attempts`
  and were not published as passing run snapshots.
- Measured economics for the 2026-12-28 runs (provider topology ledger, context and
  stage spans) are included in [`economics/README.md`](economics/README.md).
- The code review of the 2026-12-26 baseline Muse Ember 1.1 PingPong workspace is in
  [`REVIEW.md`](REVIEW.md).

## Stage call distribution

| Model | spec_gate | planner | builder | verifier_repair |
| --- | ---: | ---: | ---: | ---: |
| DeepSeek V4.1 Flash 1214 | 1 | 1 | 47 | 3 |
| Hy4.1 Flash | 1 | 1 | 22 | 10 |
| Muse Ember 1.1 | 1 | 1 | 23 | 6 |
