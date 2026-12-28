# Economic report — M01 re-evaluation

- Experiment: `m01-reeval-20261228T184345Z`
- Pricing catalog: `config/pricing.json` (`2026-12-28`, `vendor-list-2026-12-28`, SHA-256 `sha256:e2161a867ac6a1fa2dafc9f122d417c5b8514c89a06d58d56556893d84711815`)
- Attempts: 3; successful: 3; accepted: 2/3

## Accounting distinction

- **Measured usage:** provider-reported token usage and 83 physical request rows in durable ledgers; physical request count verified, usage source provider_reported for 83/83 requests. `cache_write_tokens` is partial/unavailable and is not folded into input/output.
- **Estimated cost:** computed from measured usage and the frozen vendor price list (`2026-12-28` base/off-peak rates). Generation cost coverage is complete: 3/3 attempts, 83/83 requests.
- **Actual charge:** unavailable; no billing invoice/export was accessed. Provider-reported cost is unavailable for all generation requests.
- **Independent review cost:** reviewer token usage and duration are measured; monetary cost is unavailable (session cost reported `$0.0`, no approved reviewer tariff in the catalog).

## Generation-only economics

| Metric | Value | Status / note |
| --- | ---: | --- |
| Total generation estimated cost (all attempts) | $0.078778409 | estimated; 3/3 coverage |
| Cost per Attempt | $0.026259470 | estimated |
| Cost per Successful Run | $0.026259470 | estimated |
| Cost per Accepted Service (generation-only, all attempts / 2 accepted) | $0.039389204 | estimated; includes all generation attempts (0 failed) |
| Gate Pass Rate | 3/3 = 1.000 | measured; G1–G9 final pass on all attempts |
| Acceptance Rate (reviewed services) | 2/3 = 0.667 | measured |
| Acceptance Rate (all generation attempts) | 2/3 = 0.667 | measured; separate definition |
| Time per Successful Service | 305.007 s | active wall-clock sum / 3 |
| Time per Accepted Service (active sum) | 457.510 s | active wall sum / 2 accepted |
| Time per Accepted Service (parallel makespan) | 218.000 s | 436 s makespan / 2 accepted |
| Failed Attempt Cost | $0.000000 | estimated; 0 failed attempts |
| Repair Overhead | $0.000999022 (1.268%) | estimated; 1 repair cycle on Hy4.1 Flash |
| Retry Overhead | $0.000212220 (0.269%) | estimated; 1 schema retry on DeepSeek V4.1 Flash |
| CAF | mean 15.607 | estimated proxy; per-run: {"muse-ember-1.1": 7.757652422223336, "hy4-flash": 24.45038207441395, "deepseek-v4.1-flash": 14.614045868104423} |
| Cache Hit Ratio | 93.13% cached/input | measured; per-run: {"muse-ember-1.1": 0.8550698899906685, "hy4-flash": 0.9530498877571321, "deepseek-v4.1-flash": 0.9213741617656633} |
| Total Experiment Makespan | 436.0 s | parallel series, first start to last end |

## Per-model economics

| Model | Run ID | Requests | Input | Output | Cached | Reasoning | Wall s | CAF | Cache hit | Estimated cost | Cost coverage | Acceptance |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| Muse Ember 1.1 | `20261228T184403Z-pingpong-210c82` | 15 | 309,701 | 27,956 | 264,816 | 20,776 | 138.516 | 7.758 | 85.51% | $0.013456182 | {'estimated': 15, 'provider_reported': 0, 'requests': 15, 'unavailable': 0, 'zero_marginal': 0} | Rejected |
| Hy4.1 Flash | `20261228T184403Z-pingpong-60924b` | 44 | 1,417,462 | 38,063 | 1,350,912 | 19,202 | 408.191 | 24.450 | 95.30% | $0.019406939 | {'estimated': 44, 'provider_reported': 0, 'requests': 44, 'unavailable': 0, 'zero_marginal': 0} | Accepted |
| DeepSeek V4.1 Flash 1214 | `20261228T184403Z-pingpong-9ceec0` | 24 | 737,264 | 58,637 | 679,296 | 39,605 | 368.313 | 14.614 | 92.14% | $0.045915288 | {'estimated': 24, 'provider_reported': 0, 'requests': 24, 'unavailable': 0, 'zero_marginal': 0} | Accepted |

## Independent review and total acceptance pipeline

- Reviewer sessions: 3 parallel fresh-context `final-reviewer` agents (`openai/gpt-6.2-sol`), wall-clock `141.753` s, tokens input `230,807`, output `14,102`, reasoning `3,223`, cache read `1,414,693`.
- Independent review estimated cost: **unavailable** — session-reported cost is $0.00 (not treated as actual charge), no approved reviewer tariff is in the catalog.
- Total acceptance pipeline estimated cost: **unavailable** — generation-only subtotal is $0.078778409 estimated; review cost is unavailable. Total pipeline CPAS is unavailable for the same reason; generation-only CPAS is $0.039389204.

## Interpretation limits

- One attempt per model; no statistical significance or model ranking claim is made.
- Historical serial-versus-parallel comparison is uncontrolled; no parallelism effect is inferred.
- Costs are tariff estimates, not actual billed amounts; provider-side prompt caching was not disabled.
