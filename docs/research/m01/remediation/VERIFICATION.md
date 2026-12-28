# Verification Record

## Environment

- Date: 2026-12-28 (UTC)
- Repository working directory: `/home/al/projects/my/service-factory`
- Base commit: `f176dec656f1fe2a0ea2886da3ba52e302a48a0c`
- Remediation implementation commit: `62aca183ac8740f9b087252f006a947c9ca39677`
- Branch: `remediation/m01-quality-ratchet`
- Python: 3.14.10 (`.venv`)
- uv: 0.14.0
- Docker: 29.10.1
- Host: Linux 7.3.10-4-omarchy x86_64
- Model calls: none (no paid live model calls; all generation/review checks are
  deterministic or offline scripted)

All commands used local caches inside the workspace because the sandbox could not write
the user's home cache:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" ...
DOCKER_CONFIG="$PWD/.docker-config" ...   # only where Docker CLI was needed
```

## Results

| Command | Exit | Result |
| --- | ---: | --- |
| `make check` | 0 | Format, lint, `ty`, import-linter, static ratchet and non-Docker tests passed; **1288 passed, 23 deselected** |
| `make ratchet` | 0 | Ledger valid; **83 unique regression nodes (131 pytest cases) executed and passed**; 33 lessons |
| `make demo` | 0 | 9/9 gates passed, run `20261228T153911Z-pingpong-f70ca5` |
| `make eval` | 0 | Offline demo 9/9 (run `20261228T153911Z-pingpong-f70ca5`); Docker-backed suite **23 passed, 1288 deselected**; published scan passed |
| `make scan-published` | 0 | `scan: pass (1 published path(s) clean)` |
| `pytest packages/factory/tests/test_m01_remediation.py` | 0 | **24 passed**, including 11 targeted mutation cases, a consumer-only runtime render and an OpenAPI escaping regression |
| `pytest -q tests/integration/test_runtime_surfaces.py` (rendered workspaces, both fixtures) | 0 | **14 passed** per fixture |
| generated workspace `ruff format --check`, `ruff check`, `ty check src tests` | 0 | Passed for both PingPong and echo-chain renders |

Final verification command evidence was captured after the last generator/template
change. The `make eval` result was captured after the final review fixes.

## Coverage of M01 remediation requirements

- High findings reproduced and eliminated at factory level: Kafka delivery
  semantics and metric cardinality.
- Regression tests fail for the original defect classes via eleven targeted
  mutations (see `REPRODUCTION.md`).
- G5 required factory-owned nodes expanded to one contract node plus fourteen runtime
  nodes; no existing gate criterion was removed or weakened.
- Ratchet extended with executable lessons and pinned required IDs.
- Crash/resume contract-test freshness is extended to the new runtime test file;
  protected workspace policy, gate input identity, evidence durability, approval
  digests and economic accounting tests remain green.
- Economic accounting and acceptance semantics were not modified; M01 Rejected
  verdicts are unchanged.

## Limitations

- Docker-backed `make eval` required a workspace-local `DOCKER_CONFIG` because the
  sandbox made the default Docker buildx activity directory read-only. With that
  environment override, the Docker-backed suite passed.
- No live model series was executed. Live re-evaluation remains pending per the
  protocol.
- Fault-injection, gate-reuse, approval and economics checks were exercised through the
  existing non-Docker suite and the Docker-backed eval suite; no separate paid-service
  acceptance claim is made.
- The independent review is context-isolated agent review, not a human review; see
  `INDEPENDENT_REVIEW.md`.
