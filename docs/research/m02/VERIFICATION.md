# M02 Verification Evidence

- **Date:** 2026-12-28
- **Branch:** `m02-acceptance-reliability`
- **Environment:** Linux, Python 3.14 via `uv`, repository `.venv`; Docker/Compose available (broker test and `make eval` use local Docker; no live model calls, no new paid providers, no shared home-lab modification).
- **Historical evidence:** `docs/research/m01*`, `docs/live-runs/*`, `runs/*` unchanged.

## Final verification commands and results

| Command | Result |
| --- | --- |
| `make check` (`ruff format --check`, `ruff check`, `ty check packages`, `lint-imports`, `check_ratchet`, `pytest -q -m "not docker"`) | **pass** — **1314 passed, 24 deselected in 139.77s** (earlier runs fixed approval digest and G3 import-order regressions; final run after all fixes passed) |
| `make ratchet` (`check_ratchet --run-regressions`) | **pass** — **149 passed in 51.87s**; ratchet ok; 41 lessons; 92 regression nodes; layers harness=6, harness_memory=4, loop=27, graph=4; boundaries verifier=20, evidence=7, approval=2 |
| `make scan-published` | **pass** — `scan: pass (1 published path(s) clean)` |
| `uv run pytest -q -m docker packages/factory/tests/test_m02_remediation.py::test_real_broker_exactly_one_verifier_and_targeted_mutations -p no:cacheprovider` | **pass** — 1 passed in 83.34s (later `make eval` docker suite reruns covered latest code; see below) |
| `make eval` (`demo`, full docker evaluation suite, published scan) | **pass** — offline PingPong demo G1–G9 pass; Docker-backed evaluation suite **24 passed, 1314 deselected in 481.03s**; published scan pass; `eval: pass` |
| `uv run pytest -q packages/factory/tests/test_m02_remediation.py -k "not docker"` | **pass** — all M02 runtime/mutation/openapi/compose/verifier tests passed after fixes |
| `uv run pytest -q packages/factory/tests/test_m02_review_reuse_poc.py` | **pass** — 1 passed |
| `uv run python scripts/m02_review_reuse_poc.py` | **pass** — `passed: true`, no failures |
| `git diff --check` | **pass** — no whitespace errors |
| Historical evidence check | `git status` shows no changes under `docs/research/m01*`, `docs/live-runs/*`, or `runs/` |

## Broker-backed / integration verification

- Generated runtime tests pass for both `pingpong` and `echo-chain` fixtures.
- Real-broker mutation test passed against `apache/kafka:4.3.2`: baseline PingPong HTTP
  contract test and echo-chain consumer contract test pass; duplicate produce, wrong
  correlation key, wrong topic and delayed duplicate within observation window fail;
  premature-return verifier mutation + duplicate produce passes (regression sensitivity).
- `make eval` offline demo passed G1–G9 with generated Compose (`kafka-init` topic
  creation, internal Kafka healthcheck and auto-create disabled); full Docker-backed
  evaluation suite 24/24 passed including echo-chain end-to-end, fault suite, metrics
  coverage, five consecutive runs, release/report, Kubernetes target and broker-backed
  M02 test; published scan clean.
- Crash/resume compatibility, gate reuse integrity, protected-file integrity and
  architecture import-linter constraints are covered by `make check` and the Docker
  suite (no failures). A first `make eval` run exposed two regressions fixed before the
  final pass: generated import ordering (G3) and nondeterministic repair-prompt failure
  excerpts (memory addresses/trace ids) on resume; both have regression coverage.

## Known verification boundaries

See `KNOWN_LIMITATIONS.md`. Deterministic serialization/no-publish-edit checks passed;
reviewed workspace snapshots were not manually edited. Finite observation window cannot
prove absence of arbitrarily delayed duplicates. No live model generation was run in
M02; acceptance of future generated services awaits the predeclared next experiment.
