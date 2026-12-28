# Historical live-run economics (2026-12-26 through 2026-12-28)

Deterministic economic reports generated from the local historical run stores
(`runs/`) without any new model calls. All numbers are observations; single runs per
model/date are not statistically significant and the factory code changed between dates
even though both report `factory_version: 0.1.0`.

## Files

- [`economics.json`](economics.json) / [`report.md`](report.md) — all 27 local live runs
  (11 from 2026-12-26, 5 from 2026-12-27, 11 from 2026-12-28), including
  failed/rejected/limit-exceeded attempts.
- [`2026-12-26.json`](2026-12-26.json) / [`2026-12-26.md`](2026-12-26.md) — date cohort.
- [`2026-12-27.json`](2026-12-27.json) / [`2026-12-27.md`](2026-12-27.md) — date cohort.
- [`2026-12-28.json`](2026-12-28.json) / [`2026-12-28.md`](2026-12-28.md) — date cohort
  with the new physical request ledger and context accounting.
- [`model-attribution.json`](model-attribution.json) — documented model attribution for
  legacy runs. Five failed 2026-12-26 runs have no direct model evidence and stay
  `unknown`; they are not guessed from sequence. The 2026-12-28 runs carry ledger model
  provenance directly, so no override is needed for them.
- `config/pricing.json` / `config/pricing.peak.json` — versioned vendor-list pricing
  catalogs for the three OpenCode Go models (`2026-12-28` base/off-peak rates and
  `2026-12-28-peak` with DeepSeek peak rates). All 2026-12-28 DeepSeek calls occurred
  Monday 06:02–07:43 UTC, inside DeepSeek's 06:00–10:00 UTC peak window, so the
  2026-12-28 and combined reports use `config/pricing.peak.json`; Hy4.1 Flash and Muse
  Ember 1.1 have flat rates. The legacy dates were off-peak and their cost remains
  unaccounted (legacy proxies are excluded from accounted cost).

Regenerate the combined and 2026-12-28 reports with:

```bash
uv run python scripts/economics_report.py --runs-dir runs --mode live \
  --pricing config/pricing.peak.json \
  --attribution docs/live-runs/economics/model-attribution.json \
  --output-json docs/live-runs/economics/economics.json \
  --output-md docs/live-runs/economics/report.md
uv run python scripts/economics_report.py --runs-dir runs --mode live \
  --run <2026-12-28-run-id> [--run ...] --pricing config/pricing.peak.json \
  --output-json docs/live-runs/economics/2026-12-28.json \
  --output-md docs/live-runs/economics/2026-12-28.md
```

Generate a date cohort by pointing `--runs-dir` at a directory containing only that
date's live run stores (or using repeated `--run` flags).

## Availability boundaries

The 2026-12-26 and 2026-12-27 runs predate the physical request ledger, context tables
and gate spans, so:

- tokens in/out are reconstructed from `model_calls` / `metrics.json` as estimated
  logical-row proxies (`legacy_recorded`); legacy physical attempt counts and cost
  coverage are explicitly unverified. `20261226T132217Z-pingpong-11328b` has no recorded
  usage and remains unavailable;
- cached input, cache write, reasoning tokens, provider-reported cost, estimated cost
  (no pricing catalog), retry cost (legacy retry reasons are unknown) and context
  amplification (CAF) are `unavailable`;
- wall-clock, model call/tool durations and gate statuses are recoverable;
- independent acceptance and quality-level evidence do not exist, so acceptance KPIs are
  `unavailable` (never substituted with G1–G9);
- gate operation sum/parallel overlap is unavailable for legacy runs because gate spans
  did not exist.

The 2026-12-28 runs use the v2 physical request ledger, measured provider usage and
context/stage spans:

- successful runs have measured input/output/cached/reasoning tokens, measured wall
  clock, measured gate/call durations and available CAF/proxy context ratios;
- estimated costs are available for the 8 of 11 attempts with complete measured usage
  (`$0.459105` partial total; `$0.173214` for the three successful runs and `$0.285891`
  recorded cost on failed attempts). Two Muse 403 attempts have no usage and the
  DeepSeek ReadTimeout attempt has a partially missing usage field, so cost coverage is
  8/11 (`cost_incomplete`); cost, repair-cost, failure-waste and retry-overhead KPIs
  remain `unavailable`, while per-model partial/estimated totals and per-run costs are
  reported. Cost is `estimated` from vendor list rates, not provider-reported;
- failed runs with provider HTTP 403 carry no usage (explicitly `unavailable`, never
  zero), so the 2026-12-28 `Tokens per Successful Service` aggregate is
  `unavailable` (`tokens_incomplete`) even though per-model/per-run token totals are
  reported;
- independent acceptance and quality-level evidence are still absent.

## Cohort overview

| Date | Attempts | Passed G1–G9 | Failed/rejected/limit | First attempts | First-pass rate | Overall success rate | Tokens/successful | Time/successful |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2026-12-26 | 11 | 3 | 8 | 5 | 0.400 | 0.273 | unavailable (`physical_coverage_unverified`) | 1021.20 s |
| 2026-12-27 | 5 | 3 | 2 | 3 | 0.333 | 0.600 | unavailable (`physical_coverage_unverified`) | 512.82 s |
| 2026-12-28 | 11 | 3 | 8 | 5 | 0.200 | 0.273 | unavailable (`tokens_incomplete`) | 1044.88 s |
| Combined | 27 | 9 | 18 | 7 | 0.286 | 0.333 | unavailable (`physical_coverage_unverified`) | 859.63 s |

Time per Successful Service includes all attempts (including failed attempts) divided by
G1–G9 passing attempts, as specified. Combined token coverage stays unavailable because
the legacy runs are logical-row proxies with unverified physical coverage; the
2026-12-28-only token KPI is unavailable because some failed attempts have no provider
usage. Cost KPIs remain unavailable because cost coverage is incomplete: 8/11 requests
complete for 2026-12-28 (8/27 combined including legacy unverified runs), with recorded
partial totals of `$0.459105` (2026-12-28) and successful-run estimated costs of
`$0.173214`.

## Model comparison by date (all documented attempts)

These tables include failed attempts where model attribution is documented; `unknown`
contains five undocumented 2026-12-26 failures. Stage-level tables are in the date
Markdown reports and machine-readable JSON (`by_model.<model>.stages`).

### 2026-12-26

| Model | Attempts | Passed | Failed | First attempts | Input tokens | Output tokens | Total tokens | Tokens/successful | Wall-clock | CAF | Estimated cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| deepseek-v4.1-flash | 4 | 1 | 3 | 1 | 1,314,385 | 126,598 | 1,440,983 | unavailable | 912.42 s | unavailable | unavailable |
| hy4-flash | 1 | 1 | 0 | 1 | 278,619 | 27,127 | 305,746 | unavailable | 280.52 s | unavailable | unavailable |
| muse-ember-1.1 | 1 | 1 | 0 | 1 | 544,364 | 59,024 | 603,388 | unavailable | 250.88 s | unavailable | unavailable |
| unknown | 5 | 0 | 5 | 2 | 1,238,279 | 169,384 | 1,407,663 | unavailable | 1,619.77 s | unavailable | unavailable |

### 2026-12-27

| Model | Attempts | Passed | Failed | First attempts | Input tokens | Output tokens | Total tokens | Tokens/successful | Wall-clock | CAF | Estimated cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| deepseek-v4.1-flash | 2 | 1 | 1 | 1 | 957,283 | 77,570 | 1,034,853 | unavailable | 597.99 s | unavailable | unavailable |
| hy4-flash | 2 | 1 | 1 | 1 | 1,449,921 | 72,552 | 1,522,473 | unavailable | 768.61 s | unavailable | unavailable |
| muse-ember-1.1 | 1 | 1 | 0 | 1 | 172,425 | 24,108 | 196,533 | unavailable | 171.85 s | unavailable | unavailable |

### 2026-12-28

| Model | Attempts | Passed | Failed | First attempts | Input tokens | Output tokens | Total tokens | Tokens/successful | Wall-clock | CAF | Estimated cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| deepseek-v4.1-flash | 4 | 1 | 3 | 2 | 2,741,150 partial | 280,267 partial | 3,021,417 partial | unavailable | 1909.65 s | unavailable | 0.401962 partial |
| hy4-flash | 4 | 1 | 3 | 1 | 1,409,000 | 101,415 | 1,510,415 | 1,510,420 | 1055.46 s | 12.60 | 0.0433745 estimated |
| muse-ember-1.1 | 3 | 1 | 2 | 2 | 475,222 partial | 28,358 partial | 503,580 partial | unavailable | 169.52 s | unavailable | 0.0137689 partial |

## Successful-run observations across dates

Using the committed per-run evidence (`archive/2026-12-26/`, `archive/2026-12-27/` and
the current `docs/live-runs/<model>/` reports; these exclude failed attempts; the older
dates use legacy estimated tokens while 2026-12-28 uses measured provider usage):

- DeepSeek V4.1 Flash 1214: successful 2026-12-28 run used 1,531,031 input / 94,644
  output tokens (1,625,675 total), 800.8 s active wall clock, one repair cycle and zero
  schema retries; CAF 25.98 (proxy 22.82, estimated), cache-hit ratio 95.4%, unique
  context 58,932 estimated; estimated cost `$0.143652` at DeepSeek peak rates
  (`$0.071826` at off-peak).
- Hy4.1 Flash: successful 2026-12-28 run used 597,799 input / 35,285 output tokens
  (633,084 total), 392.8 s, one repair cycle and zero schema retries; CAF 14.89 (proxy
  13.57, estimated), cache-hit ratio 89.8%, unique context 40,135 estimated; estimated
  cost `$0.015793`.
- Muse Ember 1.1: successful 2026-12-28 run used 475,222 input / 28,358 output tokens
  (503,580 total), 166.0 s, one repair cycle and zero schema retries; CAF 13.48 (proxy
  12.13, estimated), cache-hit ratio 91.0%, unique context 35,243 estimated; estimated
  cost `$0.013769`.

The 2026-12-28 series also includes the failures documented in
[`../summary.json`](../summary.json) (semantic rejection/false positive, model access
403, old token caps, protected-file E501 violations before the planner identifier fix);
cost and acceptance-based KPIs remain unavailable.

## M01 parallel live re-evaluation cohort (separate)

The post-remediation parallel live re-evaluation (factory SHA
`a0bbe78db08181f44c2cc524843445c4880f2411`, experiment `m01-reeval-20261228T184345Z`)
is recorded separately in [`2026-12-28-m01-reevaluation.json`](2026-12-28-m01-reevaluation.json)
and [`2026-12-28-m01-reevaluation.md`](2026-12-28-m01-reevaluation.md), with the full
economics narrative in
[`docs/research/m01-reevaluation/economic-report.md`](../../research/m01-reevaluation/economic-report.md).

- 3 attempts, 3 G1–G9 successful runs, 2 independently Accepted services; pricing catalog
  `config/pricing.json` (`2026-12-28` off-peak base rates).
- Generation-only estimated total: `$0.078778409`; Cost per Attempt / Successful Run
  `$0.026259470`; Cost per Accepted Service `$0.039389204` (all attempts, 2 accepted).
- Actual provider charges are unavailable; independent review monetary cost is unavailable
  (measured reviewer tokens/time are published in the research report). The cohort is not
  merged into the historical combined reports above because the factory revision and
  acceptance evidence are distinct.

## Interpretation limits

Do not treat these as controlled benchmark results: one successful run per
model/date, failed-run model attribution is incomplete for 2026-12-26, the code changed
between dates under the same `factory_version`, and the 2026-12-28 runs used different
live limits and measured-usage accounting than the legacy dates.
