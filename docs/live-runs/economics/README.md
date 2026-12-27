# Historical live-run economics (2026-12-26 / 2026-12-27)

Deterministic economic reports generated from the local historical run stores
(`runs/`) without any new model calls. All numbers are observations; single runs per
model/date are not statistically significant and the factory code changed between dates
even though both report `factory_version: 0.1.0`.

## Files

- [`economics.json`](economics.json) / [`report.md`](report.md) — all 16 local live runs
  (11 from 2026-12-26, 5 from 2026-12-27), including failed/rejected/limit-exceeded
  attempts.
- [`2026-12-26.json`](2026-12-26.json) / [`2026-12-26.md`](2026-12-26.md) — date cohort.
- [`2026-12-27.json`](2026-12-27.json) / [`2026-12-27.md`](2026-12-27.md) — date cohort.
- [`model-attribution.json`](model-attribution.json) — documented model attribution and
  provenance. Five failed 2026-12-26 runs have no direct model evidence and stay
  `unknown`; they are not guessed from sequence.

Regenerate with:

```bash
uv run python scripts/economics_report.py --runs-dir runs --mode live \
  --attribution docs/live-runs/economics/model-attribution.json \
  --output-json docs/live-runs/economics/economics.json \
  --output-md docs/live-runs/economics/report.md
```

## Availability boundaries

Historical runs predate the physical request ledger, context tables and gate spans, so:

- tokens in/out are reconstructed from `model_calls` / `metrics.json` as estimated
  logical-row proxies (`legacy_recorded`); legacy physical attempt counts and cost coverage
  are explicitly unverified. `20261226T132217Z-pingpong-11328b` has no recorded usage and
  remains unavailable;
- cached input, cache write, reasoning tokens, provider-reported cost, estimated cost
  (no pricing catalog), retry cost (legacy retry reasons are unknown) and context
  amplification (CAF) are `unavailable`;
- wall-clock, model call/tool durations and gate statuses are recoverable;
- independent acceptance and quality-level evidence do not exist, so acceptance KPIs are
  `unavailable` (never substituted with G1–G9);
- gate operation sum/parallel overlap is unavailable for legacy runs because gate spans
  did not exist.

## Cohort overview

| Date | Attempts | Passed G1–G9 | Failed/rejected/limit | First attempts | First-pass rate | Overall success rate | Tokens/successful | Time/successful |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2026-12-26 | 11 | 3 | 8 | 5 | 0.400 | 0.273 | unavailable (`physical_coverage_unverified`) | 1021.20 s |
| 2026-12-27 | 5 | 3 | 2 | 3 | 0.333 | 0.600 | unavailable (`physical_coverage_unverified`) | 512.82 s |
| Combined | 16 | 6 | 10 | 5 | 0.400 | 0.375 | unavailable (`physical_coverage_unverified`) | 767.01 s |

Time per Successful Service includes all attempts (including failed attempts) divided by
G1–G9 passing attempts, as specified. Tokens per Successful Service is explicitly
unavailable because these legacy logical rows are physical-request proxies with unverified
attempt coverage (and the reported token totals are estimated); the per-run/date token
totals remain available with `estimated` status. Cost KPIs are unavailable because
historical runs have no measured usage for every failed request and no approved pricing
catalog.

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

## Successful-run observations across dates

Using the committed per-run evidence (`archive/2026-12-26/` and the current
`docs/live-runs/<model>/` reports; these exclude failed attempts):

- DeepSeek V4.1 Flash passing run: 580,043 -> 1,028,456 total tokens, 428.5 s -> 551.6 s,
  repair attempts 1 -> 2, schema retries 3 -> 0.
- Hy4.1 Flash passing run: 305,746 -> 468,121 total tokens, 280.5 s -> 270.6 s,
  repair attempts 0 -> 1, schema retries 0 -> 0.
- Muse Ember 1.1 passing run: 603,388 -> 196,533 total tokens, 250.9 s -> 171.8 s,
  repair attempts 1 -> 1, schema retries 0 -> 0.

The 2026-12-27 attempts also include one rejected spec (DeepSeek) and one
protected-file-violation failure (Hy4) before the passing reruns. Repair/retry overhead
ratios and cost per successful service are unavailable because cost is unavailable and
legacy retry reasons are unknown; repair attempt counts and request/outcome counts remain
recorded per run from durable events/checkpoints where available.

## Interpretation limits

Do not treat these as controlled benchmark results: there is one run per successful
model/date, failed-run model attribution is incomplete, the code changed between dates
under the same `factory_version`, and several economic fields did not exist when the
historical runs were produced.
