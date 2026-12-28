# Economic cohort report

- Attempts: `3`
- Successful attempts: `3`
- Failed attempts: `0`
- First attempts: `3`
- Accepted services: `2`
- Pricing versions: `2026-12-28`

## KPIs

| Metric | Value | Status | Reason |
| --- | ---: | --- | --- |
| Cost per Attempt | 0.0262595 | estimated |  |
| Cost per Successful Service | 0.0262595 | estimated |  |
| Cost per Accepted Service | 0.0393892 | estimated |  |
| Cost per Quality Level | 0.0393892 | estimated |  |
| First-pass Success Rate | 1 | measured |  |
| Overall Attempt Success Rate | 1 | measured |  |
| Repair Cost Ratio | 0.0126814 | estimated |  |
| Failure Waste Ratio | 0 | estimated |  |
| Retry Overhead Ratio | 0.00269389 | estimated |  |
| Tokens per Successful Service | 863028 | estimated |  |
| Time per Successful Service | 305.007 | estimated |  |

## Models

| Model | Attempts | Success | Failed | First | Input tokens | Output tokens | Wall s | Cost | Cost status | Repair cost | Retry cost | Fallback cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| deepseek-v4.1-flash | 1 | 1 | 0 | 1 | 737264 | 58637 | 368.313 | 0.0459153 | estimated | 0 | 0.00021222 | 0 |
| hy4-flash | 1 | 1 | 0 | 1 | 1.41746e+06 | 38063 | 408.191 | 0.0194069 | estimated | 0.000999022 | 0 | 0 |
| muse-ember-1.1 | 1 | 1 | 0 | 1 | 309701 | 27956 | 138.516 | 0.0134562 | estimated | 0 | 0 | 0 |

## Model economics

| Model | CAF | Unique context | Tokens/success | Time/success s | Cost/success | Repair ratio | Retry ratio | Fallback ratio |
| --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |
| deepseek-v4.1-flash | 14.614 | 50449 | 795901 | 368.313 | 0.0459153 | 0 | 0.00462199 | 0 |
| hy4-flash | 24.4504 | 57973 | 1.45552e+06 | 408.191 | 0.0194069 | 0.0514776 | 0 | 0 |
| muse-ember-1.1 | 7.75765 | 39922 | 337657 | 138.516 | 0.0134562 | 0 | 0 | 0 |

## Model stage consumption

| Model | Stage | Calls | API req | Input tokens | Output tokens | Total tokens | Wall s | Cost |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| deepseek-v4.1-flash | builder | 22 | 22 | 731932 | 54663 | 786595 | 307.58 | 0.0427311 |
| deepseek-v4.1-flash | dod_report | 0 | 0 | 0 | 0 | 0 | 0.102 | 0 |
| deepseek-v4.1-flash | human_gate | 0 | 0 | 0 | 0 | 0 | 0.018 | 0 |
| deepseek-v4.1-flash | planner | 1 | 1 | 3937 | 505 | 4442 | 4.369 | 0.00089355 |
| deepseek-v4.1-flash | release_verify | 0 | 0 | 0 | 0 | 0 | 23.614 | 0 |
| deepseek-v4.1-flash | spec_gate | 1 | 1 | 1395 | 3469 | 4864 | 20.639 | 0.00229065 |
| deepseek-v4.1-flash | verifier_repair | 0 | 0 | 0 | 0 | 0 | 11.557 | 0 |
| hy4-flash | builder | 39 | 39 | 1.39957e+06 | 28282 | 1.42786e+06 | 276.871 | 0.0158522 |
| hy4-flash | dod_report | 0 | 0 | 0 | 0 | 0 | 0.025 | 0 |
| hy4-flash | human_gate | 0 | 0 | 0 | 0 | 0 | 0.021 | 0 |
| hy4-flash | planner | 1 | 1 | 3853 | 2063 | 5916 | 16.315 | 0.000849413 |
| hy4-flash | release_verify | 0 | 0 | 0 | 0 | 0 | 24.776 | 0 |
| hy4-flash | spec_gate | 1 | 1 | 1398 | 5724 | 7122 | 50.194 | 0.0017063 |
| hy4-flash | verifier_repair | 3 | 3 | 12638 | 1994 | 14632 | 39.141 | 0.000999022 |
| muse-ember-1.1 | builder | 13 | 13 | 304008 | 24980 | 328988 | 91.363 | 0.0120161 |
| muse-ember-1.1 | dod_report | 0 | 0 | 0 | 0 | 0 | 0.12 | 0 |
| muse-ember-1.1 | human_gate | 0 | 0 | 0 | 0 | 0 | 0.019 | 0 |
| muse-ember-1.1 | planner | 1 | 1 | 4204 | 763 | 4967 | 2.764 | 0.00056133 |
| muse-ember-1.1 | release_verify | 0 | 0 | 0 | 0 | 0 | 23.89 | 0 |
| muse-ember-1.1 | spec_gate | 1 | 1 | 1489 | 2213 | 3702 | 8.155 | 0.00087878 |
| muse-ember-1.1 | verifier_repair | 0 | 0 | 0 | 0 | 0 | 11.678 | 0 |

## Runs

| Run | Created | Model | Status | Success | Failure | Repairs | Schema retries | Manual | First | Input | Output | Tokens | Wall s | Cost | Cost status | Acceptance |
| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| 20261228T184403Z-pingpong-210c82 | 2026-12-28T18:44:03Z | muse-ember-1.1 | completed | True |  | 0 | 0 | 2 | True | 309701.0 | 27956.0 | 337657.0 | 138.516 | 0.013456182 | estimated | rejected |
| 20261228T184403Z-pingpong-60924b | 2026-12-28T18:44:03Z | hy4-flash | completed | True |  | 1 | 0 | 2 | True | 1417462.0 | 38063.0 | 1455525.0 | 408.191 | 0.019406939 | estimated | accepted |
| 20261228T184403Z-pingpong-9ceec0 | 2026-12-28T18:44:03Z | deepseek-v4.1-flash | completed | True |  | 0 | 1 | 2 | True | 737264.0 | 58637.0 | 795901.0 | 368.313 | 0.045915288 | estimated | accepted |
