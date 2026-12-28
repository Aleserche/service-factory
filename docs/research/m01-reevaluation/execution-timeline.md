# Parallel execution timeline — M01 re-evaluation

- Experiment: `m01-reeval-20261228T184345Z`
- Wrapper launch: `2026-12-28T18:44:00Z`
- Phase-1 return: `2026-12-28T18:45:10Z` (exit 0)
- Approvals window: `2026-12-28T18:45:30Z` → `2026-12-28T18:45:34Z`
- Series window: `2026-12-28T18:44:03Z` → `2026-12-28T18:51:19Z`
- Total makespan: **436.0 s**
- Peak concurrent runs: **3**
- Overlap ≥2: **434.0 s**; 3-way overlap: **220.0 s**

| Model | Run ID | Start | End | Duration |
| --- | --- | --- | --- | ---: |
| Muse Ember 1.1 | `20261228T184403Z-pingpong-210c82` | 2026-12-28T18:44:03Z | 2026-12-28T18:47:43Z | 220.0 s |
| Hy4.1 Flash | `20261228T184403Z-pingpong-60924b` | 2026-12-28T18:44:03Z | 2026-12-28T18:51:17Z | 434.0 s |
| DeepSeek V4.1 Flash 1214 | `20261228T184403Z-pingpong-9ceec0` | 2026-12-28T18:44:03Z | 2026-12-28T18:51:19Z | 436.0 s |

## Concurrency segments

| Start | End | Duration | Concurrent | Active models |
| --- | --- | ---: | ---: | --- |
| 2026-12-28T18:44:03Z | 2026-12-28T18:47:43Z | 220.0 s | 3 | deepseek-v4.1-flash, hy4-flash, muse-ember-1.1 |
| 2026-12-28T18:47:43Z | 2026-12-28T18:51:17Z | 214.0 s | 2 | deepseek-v4.1-flash, hy4-flash |
| 2026-12-28T18:51:17Z | 2026-12-28T18:51:19Z | 2.0 s | 1 | deepseek-v4.1-flash |
