# Economic cohort report

- Attempts: `16`
- Successful attempts: `6`
- Failed attempts: `10`
- First attempts: `5`
- Accepted services: `0`
- Pricing versions: unavailable

## KPIs

| Metric | Value | Status | Reason |
| --- | ---: | --- | --- |
| Cost per Attempt | unavailable | unavailable | cost_incomplete |
| Cost per Successful Service | unavailable | unavailable | cost_incomplete |
| Cost per Accepted Service | unavailable | unavailable | independent_acceptance_unavailable |
| Cost per Quality Level | unavailable | unavailable | quality_threshold_unavailable |
| First-pass Success Rate | 0.4 | measured |  |
| Overall Attempt Success Rate | 0.375 | measured |  |
| Repair Cost Ratio | unavailable | unavailable | repair_cost_incomplete |
| Failure Waste Ratio | unavailable | unavailable | failure_cost_unavailable |
| Retry Overhead Ratio | unavailable | unavailable | retry_cost_unavailable |
| Tokens per Successful Service | unavailable | unavailable | physical_coverage_unverified |
| Time per Successful Service | 767.007 | estimated |  |

## Models

| Model | Attempts | Success | Failed | First | Input tokens | Output tokens | Wall s | Cost | Cost status | Repair cost | Retry cost | Fallback cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| deepseek-v4.1-flash | 6 | 2 | 4 | 1 | 2.27167e+06 | 204168 | 1510.41 | unavailable | unavailable | 0 [partial] | unavailable | 0 |
| hy4-flash | 3 | 2 | 1 | 1 | 1.72854e+06 | 99679 | 1049.13 | unavailable | unavailable | 0 [partial] | unavailable | 0 |
| muse-ember-1.1 | 2 | 2 | 0 | 1 | 716789 | 83132 | 422.727 | unavailable | unavailable | unavailable | unavailable | 0 |
| unknown | 5 | 0 | 5 | 2 | 1.23828e+06 [partial] | 169384 [partial] | 1619.77 | unavailable | unavailable | 0 [partial] | unavailable | 0 |

## Model economics

| Model | CAF | Unique context | Tokens/success | Time/success s | Cost/success | Repair ratio | Retry ratio | Fallback ratio |
| --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |
| deepseek-v4.1-flash | unavailable | unavailable | unavailable | 755.206 | unavailable | unavailable | unavailable | unavailable |
| hy4-flash | unavailable | unavailable | unavailable | 524.566 | unavailable | unavailable | unavailable | unavailable |
| muse-ember-1.1 | unavailable | unavailable | unavailable | 211.363 | unavailable | unavailable | unavailable | unavailable |
| unknown | unavailable | unavailable | unavailable | unavailable | unavailable | unavailable | unavailable | unavailable |

## Model stage consumption

| Model | Stage | Calls | API req | Input tokens | Output tokens | Total tokens | Wall s | Cost |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| deepseek-v4.1-flash | builder | 102 | 102 | 2.14509e+06 | 141540 | 2.28663e+06 | 935.686 | unavailable |
| deepseek-v4.1-flash | dod_report | 0 | 0 | 0 | 0 | 0 | 0.10628 | 0 |
| deepseek-v4.1-flash | human_gate | 0 | 0 | 0 | 0 | 0 | 0.122384 | 0 |
| deepseek-v4.1-flash | planner | 5 | 5 | 18570 | 3138 | 21708 | 24.8064 | unavailable |
| deepseek-v4.1-flash | release_verify | 0 | 0 | 0 | 0 | 0 | 86.4332 | 0 |
| deepseek-v4.1-flash | spec_gate | 11 | 11 | 15480 | 34661 | 50141 | 266.72 | unavailable |
| deepseek-v4.1-flash | verifier_repair | 13 | 13 | 92526 | 24829 | 117355 | 196.216 | unavailable |
| hy4-flash | builder | 63 | 63 | 1.30282e+06 | 57807 | 1.36063e+06 | 541.001 | unavailable |
| hy4-flash | dod_report | 0 | 0 | 0 | 0 | 0 | 0.089543 | 0 |
| hy4-flash | human_gate | 0 | 0 | 0 | 0 | 0 | 0.070068 | 0 |
| hy4-flash | planner | 3 | 3 | 10896 | 9076 | 19972 | 68.1141 | unavailable |
| hy4-flash | release_verify | 0 | 0 | 0 | 0 | 0 | 58.3266 | 0 |
| hy4-flash | spec_gate | 3 | 3 | 4194 | 15773 | 19967 | 134.267 | unavailable |
| hy4-flash | verifier_repair | 29 | 29 | 410625 | 17023 | 427648 | 247.234 | 0 [partial] |
| muse-ember-1.1 | builder | 33 | 33 | 527547 | 34531 | 562078 | 142.12 | unavailable |
| muse-ember-1.1 | dod_report | 0 | 0 | 0 | 0 | 0 | 0.096597 | 0 |
| muse-ember-1.1 | human_gate | 0 | 0 | 0 | 0 | 0 | 0.04837 | 0 |
| muse-ember-1.1 | planner | 2 | 2 | 7902 | 2394 | 10296 | 10.5285 | unavailable |
| muse-ember-1.1 | release_verify | 0 | 0 | 0 | 0 | 0 | 97.0556 | 0 |
| muse-ember-1.1 | spec_gate | 2 | 2 | 2978 | 2780 | 5758 | 9.72967 | unavailable |
| muse-ember-1.1 | verifier_repair | 12 | 12 | 178362 | 43427 | 221789 | 163.147 | unavailable |
| unknown | builder | 42 | 42 | 734177 | 30172 | 764349 | 304.664 | unavailable |
| unknown | human_gate | 0 | 0 | 0 | 0 | 0 | 0.046104 | 0 |
| unknown | planner | 2 | 2 | 7264 | 4932 | 12196 | 37.4613 | unavailable |
| unknown | spec_gate | 8 | 8 | 10171 [partial] | 30023 [partial] | 40194 [partial] | 425.574 | unavailable |
| unknown | verifier_repair | 39 | 39 | 486667 | 104257 | 590924 | 852.417 | unavailable |

## Runs

| Run | Created | Model | Status | Success | Failure | Repairs | Schema retries | Manual | First | Input | Output | Tokens | Wall s | Cost | Cost status | Acceptance |
| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| 20261226T132217Z-pingpong-11328b | 2026-12-26T13:22:18Z | unknown | limit_exceeded | False | limit_exceeded | 0 | 0 | 0 | True | unavailable | unavailable | unavailable | 120.367 | unavailable | unavailable | unavailable |
| 20261226T132455Z-pingpong-640608 | 2026-12-26T13:24:55Z | unknown | rejected_spec | False | rejected_spec | 0 | 0 | 0 | True | 1711.0 | 7097.0 | 8808.0 | 108.944 | unavailable | unavailable | unavailable |
| 20261226T133319Z-pingpong-6e7985 | 2026-12-26T13:33:19Z | deepseek-v4.1-flash | limit_exceeded | False | limit_exceeded | 0 | 1 | 2 | True | 88797.0 | 8731.0 | 97528.0 | 73.697 | unavailable | unavailable | unavailable |
| 20261226T133506Z-pingpong-a92929 | 2026-12-26T13:35:07Z | deepseek-v4.1-flash | limit_exceeded | False | limit_exceeded | 0 | 2 | 2 | False | 589719.0 | 44980.0 | 634699.0 | 303.939 | unavailable | unavailable | unavailable |
| 20261226T134201Z-pingpong-6a52b5 | 2026-12-26T13:42:01Z | unknown | rejected_spec | False | rejected_spec | 0 | 2 | 0 | False | 4239.0 | 6144.0 | 10383.0 | 50.173 | unavailable | unavailable | unavailable |
| 20261226T134308Z-pingpong-98f5b9 | 2026-12-26T13:43:08Z | deepseek-v4.1-flash | failed | False | model_output_invalid | 0 | 0 | 2 | False | 113231.0 | 15482.0 | 128713.0 | 106.318 | unavailable | unavailable | unavailable |
| 20261226T134541Z-pingpong-1eecf7 | 2026-12-26T13:45:41Z | deepseek-v4.1-flash | completed | True |  | 1 | 2 | 2 | False | 522638.0 | 57405.0 | 580043.0 | 428.466 | unavailable | unavailable | unavailable |
| 20261226T151509Z-pingpong-3d3e58 | 2026-12-26T15:15:10Z | unknown | failed | False | model_output_invalid | 0 | 0 | 2 | False | 517013.0 | 104050.0 | 621063.0 | 807.409 | unavailable | unavailable | unavailable |
| 20261226T153215Z-pingpong-4f000d | 2026-12-26T15:32:15Z | unknown | failed | False | gate_failed | 3 | 1 | 2 | False | 715316.0 | 52093.0 | 767409.0 | 532.878 | unavailable | unavailable | unavailable |
| 20261226T154421Z-pingpong-33d004 | 2026-12-26T15:44:22Z | hy4-flash | completed | True |  | 0 | 0 | 2 | True | 278619.0 | 27127.0 | 305746.0 | 280.522 | unavailable | unavailable | unavailable |
| 20261226T155854Z-pingpong-b2db6a | 2026-12-26T15:58:54Z | muse-ember-1.1 | completed | True |  | 1 | 0 | 2 | True | 544364.0 | 59024.0 | 603388.0 | 250.877 | unavailable | unavailable | unavailable |
| 20261227T151038Z-pingpong-c46e48 | 2026-12-27T15:10:38Z | deepseek-v4.1-flash | rejected_spec | False | rejected_spec | 0 | 0 | 0 | False | 1395.0 | 5002.0 | 6397.0 | 46.423 | unavailable | unavailable | unavailable |
| 20261227T151125Z-pingpong-504a0f | 2026-12-27T15:11:25Z | hy4-flash | failed | False | protected_file_violation | 0 | 0 | 2 | False | 1003362.0 | 50990.0 | 1054352.0 | 497.963 | unavailable | unavailable | unavailable |
| 20261227T151945Z-pingpong-b1ad02 | 2026-12-27T15:19:45Z | muse-ember-1.1 | completed | True |  | 1 | 0 | 2 | False | 172425.0 | 24108.0 | 196533.0 | 171.85 | unavailable | unavailable | unavailable |
| 20261227T152343Z-pingpong-fa4946 | 2026-12-27T15:23:43Z | deepseek-v4.1-flash | completed | True |  | 2 | 0 | 2 | False | 955888.0 | 72568.0 | 1028456.0 | 551.569 | unavailable | unavailable | unavailable |
| 20261227T153256Z-pingpong-e787ee | 2026-12-27T15:32:56Z | hy4-flash | completed | True |  | 1 | 0 | 2 | False | 446559.0 | 21562.0 | 468121.0 | 270.647 | unavailable | unavailable | unavailable |
