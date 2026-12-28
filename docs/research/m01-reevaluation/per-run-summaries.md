# Per-run summaries — M01 re-evaluation

| Model | Run ID | Terminal | G1–G9 | External wall | Active wall | Physical requests | Input / output | Cached input | Reasoning | CAF | Repairs | Schema retries | Estimated cost |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Muse Ember 1.1 | `20261228T184403Z-pingpong-210c82` | completed | 9/9 | 220.0s | 138.516s | 15 | 309,701 / 27,956 | 264,816 | 20,776 | 7.757652422223336 | 0 | 0 | $0.013456 |
| Hy4.1 Flash | `20261228T184403Z-pingpong-60924b` | completed | 9/9 | 434.0s | 408.191s | 44 | 1,417,462 / 38,063 | 1,350,912 | 19,202 | 24.45038207441395 | 1 | 0 | $0.019407 |
| DeepSeek V4.1 Flash 1214 | `20261228T184403Z-pingpong-9ceec0` | completed | 9/9 | 436.0s | 368.313s | 24 | 737,264 / 58,637 | 679,296 | 39,605 | 14.614045868104423 | 0 | 1 | $0.045915 |

## Stage durations (active wall clock, seconds)

### Muse Ember 1.1 — `20261228T184403Z-pingpong-210c82`

| Stage | Wall | Gate/verify | Model API | Tool | Provider requests |
| --- | ---: | ---: | ---: | ---: | ---: |
| builder | 91.363 | 0.000 | 90.037 | 0.627 | 13 |
| dod_report | 0.120 | 0.000 | 0.000 | 0.000 | 0 |
| human_gate | 0.019 | 0.000 | 0.000 | 0.000 | 0 |
| planner | 2.764 | 0.000 | 2.694 | 0.000 | 1 |
| release_verify | 23.890 | 23.856 | 0.000 | 0.000 | 0 |
| spec_gate | 8.155 | 0.000 | 8.048 | 0.000 | 1 |
| verifier_repair | 11.678 | 13.300 | 0.000 | 0.000 | 0 |

### Hy4.1 Flash — `20261228T184403Z-pingpong-60924b`

| Stage | Wall | Gate/verify | Model API | Tool | Provider requests |
| --- | ---: | ---: | ---: | ---: | ---: |
| builder | 276.871 | 0.000 | 274.582 | 0.674 | 39 |
| dod_report | 0.025 | 0.000 | 0.000 | 0.000 | 0 |
| human_gate | 0.021 | 0.000 | 0.000 | 0.000 | 0 |
| planner | 16.315 | 0.000 | 16.261 | 0.000 | 1 |
| release_verify | 24.776 | 24.764 | 0.000 | 0.000 | 0 |
| spec_gate | 50.194 | 0.000 | 50.076 | 0.000 | 1 |
| verifier_repair | 39.141 | 27.796 | 16.713 | 0.018 | 3 |

### DeepSeek V4.1 Flash 1214 — `20261228T184403Z-pingpong-9ceec0`

| Stage | Wall | Gate/verify | Model API | Tool | Provider requests |
| --- | ---: | ---: | ---: | ---: | ---: |
| builder | 307.580 | 0.000 | 305.808 | 0.624 | 22 |
| dod_report | 0.102 | 0.000 | 0.000 | 0.000 | 0 |
| human_gate | 0.018 | 0.000 | 0.000 | 0.000 | 0 |
| planner | 4.369 | 0.000 | 4.317 | 0.000 | 1 |
| release_verify | 23.614 | 23.581 | 0.000 | 0.000 | 0 |
| spec_gate | 20.639 | 0.000 | 20.536 | 0.000 | 1 |
| verifier_repair | 11.557 | 13.021 | 0.000 | 0.000 | 0 |
