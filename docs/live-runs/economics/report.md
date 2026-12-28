# Economic cohort report

- Attempts: `27`
- Successful attempts: `9`
- Failed attempts: `18`
- First attempts: `7`
- Accepted services: `0`
- Pricing versions: `2026-12-28-peak`

## KPIs

| Metric | Value | Status | Reason |
| --- | ---: | --- | --- |
| Cost per Attempt | unavailable | unavailable | cost_incomplete |
| Cost per Successful Service | unavailable | unavailable | cost_incomplete |
| Cost per Accepted Service | unavailable | unavailable | independent_acceptance_unavailable |
| Cost per Quality Level | unavailable | unavailable | quality_threshold_unavailable |
| First-pass Success Rate | 0.285714 | measured |  |
| Overall Attempt Success Rate | 0.333333 | measured |  |
| Repair Cost Ratio | unavailable | unavailable | repair_cost_incomplete |
| Failure Waste Ratio | unavailable | unavailable | failure_cost_incomplete |
| Retry Overhead Ratio | unavailable | unavailable | retry_cost_incomplete |
| Tokens per Successful Service | unavailable | unavailable | physical_coverage_unverified |
| Time per Successful Service | 859.63 | estimated |  |

## Models

| Model | Attempts | Success | Failed | First | Input tokens | Output tokens | Wall s | Cost | Cost status | Repair cost | Retry cost | Fallback cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| deepseek-v4.1-flash | 10 | 3 | 7 | 2 | 5.01282e+06 [partial] | 484435 [partial] | 3420.06 | 0.401962 [partial] | partial | 0.066525 [partial] | 0.00070908 [partial] | 0 |
| hy4-flash | 7 | 3 | 4 | 1 | 3.13754e+06 | 201094 | 2104.59 | 0.0433745 [partial] | partial | 0.00742116 [partial] | 0 [partial] | 0 |
| muse-ember-1.1 | 5 | 3 | 2 | 2 | 1.19201e+06 [partial] | 111490 [partial] | 592.246 | 0.0137689 [partial] | partial | 0.00138881 [partial] | 0 [partial] | 0 |
| unknown | 5 | 0 | 5 | 2 | 1.23828e+06 [partial] | 169384 [partial] | 1619.77 | unavailable | unavailable | 0 [partial] | unavailable | 0 |

## Model economics

| Model | CAF | Unique context | Tokens/success | Time/success s | Cost/success | Repair ratio | Retry ratio | Fallback ratio |
| --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |
| deepseek-v4.1-flash | unavailable | 131101 [partial] | unavailable | 1140.02 | unavailable | unavailable | unavailable | unavailable |
| hy4-flash | unavailable | 111850 [partial] | unavailable | 701.531 | unavailable | unavailable | unavailable | unavailable |
| muse-ember-1.1 | unavailable | 38329 [partial] | unavailable | 197.415 | unavailable | unavailable | unavailable | unavailable |
| unknown | unavailable | unavailable | unavailable | unavailable | unavailable | unavailable | unavailable | unavailable |

## Model stage consumption

| Model | Stage | Calls | API req | Input tokens | Output tokens | Total tokens | Wall s | Cost |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| deepseek-v4.1-flash | builder | 177 | 177 | 4.74493e+06 | 355366 | 5.1003e+06 | 2272 | 0.309945 [partial] |
| deepseek-v4.1-flash | dod_report | 0 | 0 | 0 | 0 | 0 | 0.13128 | 0 |
| deepseek-v4.1-flash | human_gate | 0 | 0 | 0 | 0 | 0 | 0.162384 | 0 |
| deepseek-v4.1-flash | planner | 7 | 7 | 26093 | 4139 | 30232 | 41.6904 | 0.0034581 [partial] |
| deepseek-v4.1-flash | release_verify | 0 | 0 | 0 | 0 | 0 | 110.456 | 0 |
| deepseek-v4.1-flash | spec_gate | 17 | 17 | 19665 [partial] | 51976 [partial] | 71641 [partial] | 506.695 | 0.0220335 [partial] |
| deepseek-v4.1-flash | verifier_repair | 26 | 26 | 222128 | 72954 | 295082 | 488.58 | 0.066525 [partial] |
| hy4-flash | builder | 116 | 116 | 2.39998e+06 | 112495 | 2.51247e+06 | 1088.05 | 0.0248463 [partial] |
| hy4-flash | dod_report | 0 | 0 | 0 | 0 | 0 | 0.120543 | 0 |
| hy4-flash | human_gate | 0 | 0 | 0 | 0 | 0 | 0.126068 | 0 |
| hy4-flash | planner | 6 | 6 | 21886 | 15546 | 37432 | 121.009 | 0.00258737 [partial] |
| hy4-flash | release_verify | 0 | 0 | 0 | 0 | 0 | 82.0726 | 0 |
| hy4-flash | spec_gate | 7 | 7 | 9786 | 44699 | 54485 | 391.578 | 0.00851965 [partial] |
| hy4-flash | verifier_repair | 49 | 49 | 705893 | 28354 | 734247 | 421.264 | 0.00742116 [partial] |
| muse-ember-1.1 | builder | 56 | 56 | 976887 | 56784 | 1.03367e+06 | 239.752 | 0.0108513 [partial] |
| muse-ember-1.1 | dod_report | 0 | 0 | 0 | 0 | 0 | 0.125597 | 0 |
| muse-ember-1.1 | human_gate | 0 | 0 | 0 | 0 | 0 | 0.06837 | 0 |
| muse-ember-1.1 | planner | 3 | 3 | 11853 | 3950 | 15803 | 15.1715 | 0.00082117 [partial] |
| muse-ember-1.1 | release_verify | 0 | 0 | 0 | 0 | 0 | 120.876 | 0 |
| muse-ember-1.1 | spec_gate | 9 | 9 | 4467 [partial] | 4504 [partial] | 8971 [partial] | 19.1387 | 0.00070763 [partial] |
| muse-ember-1.1 | verifier_repair | 18 | 18 | 198804 | 46252 | 245056 | 196.4 | 0.00138881 [partial] |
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
| 20261228T060220Z-pingpong-134174 | 2026-12-28T06:02:21Z | deepseek-v4.1-flash | rejected_spec | False | rejected_spec | 0 | 0 | 0 | False | 1395.0 | 2986.0 | 4381.0 | 26.633 | 0.0040016999999999995 | estimated | unavailable |
| 20261228T060220Z-pingpong-66196e | 2026-12-28T06:02:21Z | muse-ember-1.1 | failed | False | model_unavailable | 0 | 0 | 0 | True | unavailable | unavailable | unavailable | 1.831 | unavailable | unavailable | unavailable |
| 20261228T060220Z-pingpong-d00636 | 2026-12-28T06:02:21Z | hy4-flash | limit_exceeded | False | limit_exceeded | 0 | 0 | 2 | False | 97038.0 | 11712.0 | 108750.0 | 110.489 | 0.005384084000000001 | estimated | unavailable |
| 20261228T060658Z-pingpong-b17c82 | 2026-12-28T06:06:58Z | deepseek-v4.1-flash | failed | False | model_unavailable | 0 | 2 | 0 | True | 2817.0 | 16384.0 | 19201.0 | 120.233 | unavailable | partial | unavailable |
| 20261228T060658Z-pingpong-be6d6c | 2026-12-28T06:06:58Z | muse-ember-1.1 | failed | False | model_unavailable | 0 | 0 | 0 | False | unavailable | unavailable | unavailable | 1.643 | unavailable | unavailable | unavailable |
| 20261228T062346Z-pingpong-02cdd7 | 2026-12-28T06:23:47Z | hy4-flash | rejected_spec | False | rejected_spec | 0 | 0 | 0 | False | 1398.0 | 11505.0 | 12903.0 | 98.427 | 0.0033307650000000003 | estimated | unavailable |
| 20261228T062346Z-pingpong-600506 | 2026-12-28T06:23:47Z | deepseek-v4.1-flash | failed | False | protected_file_violation | 1 | 1 | 2 | False | 1208726.0 | 182637.0 | 1391363.0 | 961.939 | 0.254308536 | estimated | unavailable |
| 20261228T070357Z-pingpong-ad2299 | 2026-12-28T07:03:57Z | muse-ember-1.1 | completed | True |  | 1 | 0 | 2 | False | 475222.0 | 28358.0 | 503580.0 | 166.045 | 0.013768872 | estimated | unavailable |
| 20261228T071808Z-pingpong-9aeeb2 | 2026-12-28T07:18:08Z | hy4-flash | failed | False | protected_file_violation | 1 | 0 | 2 | False | 712766.0 | 42913.0 | 755679.0 | 453.752 | 0.018866349 | estimated | unavailable |
| 20261228T072931Z-pingpong-d2892d | 2026-12-28T07:29:31Z | deepseek-v4.1-flash | completed | True |  | 1 | 0 | 2 | False | 1531031.0 | 94644.0 | 1625675.0 | 800.841 | 0.14365150799999998 | estimated | unavailable |
| 20261228T073115Z-pingpong-f5182e | 2026-12-28T07:31:15Z | hy4-flash | completed | True |  | 1 | 0 | 2 | False | 597799.0 | 35285.0 | 633084.0 | 392.792 | 0.015793271 | estimated | unavailable |
