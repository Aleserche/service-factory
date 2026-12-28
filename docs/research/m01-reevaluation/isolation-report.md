# Run isolation report — M01 re-evaluation

Three concurrent attempts had independent run IDs, workspaces, SQLite state, approval records, evidence/tool/economic ledgers, traces, Compose projects, images, containers, networks, volumes, Kafka resources, host ports and temporary directories. No cross-run result, cache, verification artifact or approval reuse was observed. Cleanup was scoped to each run; after completion only the pre-existing monitoring containers/network remained.

## Per-run isolated identifiers

| Model | Run ID | Compose project | Image tag | Approval count | Gate records | State DB SHA-256 |
| --- | --- | --- | --- | ---: | ---: | --- |
| deepseek-v4.1-flash | `20261228T184403Z-pingpong-9ceec0` | `sf-pingpong-0639419c33d6` | `pingpong:factory-0639419c33d6` | 1 | 9 | `sha256:6a3db7f460d3f53ebf8f1ddd7b64d965b44b1c9b4576fca604ab071723d81345` |
| hy4-flash | `20261228T184403Z-pingpong-60924b` | `sf-pingpong-291547e1f477` | `pingpong:factory-291547e1f477` | 1 | 12 | `sha256:ea357104a6e873fa7981af61d558a9bc07d10678f6d997c093532e7d1da61846` |
| muse-ember-1.1 | `20261228T184403Z-pingpong-210c82` | `sf-pingpong-421f52758ca7` | `pingpong:factory-421f52758ca7` | 1 | 9 | `sha256:a31908b2e10a455f6fee32c3f3ff8719c4316d0c87a4496b520b8b3cdc01db41` |

- All Compose projects unique: **True**; all image tags unique: **True**; all observed host ports unique: **True** ([37145, 38701, 44555, 44841, 45273, 46599, 48433, 55523, 56807]).
- Each run had exactly one approval decision `yes` by `Al`, bound to template manifest digest `sha256:11188390eba026eebc31ee6e70d2accd522f0cae484a293e4d5913469408dd78`.
- Cleanup verification: after completion `none` run containers/networks/volumes/compose projects remained; only pre-existing monitoring resources remained.
- Provider prompt caching: Provider-side prompt caching was left enabled by design and is not a cross-run artifact reuse; session affinity header is derived from run_id; no approval/state/evidence reuse across runs.

## Limitations

- Isolation is process/container/filesystem/port isolation on one dedicated VM, not a hostile multi-tenant OS sandbox.
- The generated pytest integration tests use random testcontainers container names, so three short-lived containers could not be attributed to one run from Prometheus labels alone.
- Approval records are in per-run SQLite files and bind digests; the approver name came from the owner authorization in the session.
