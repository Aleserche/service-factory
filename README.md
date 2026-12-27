# Service Factory

> **Service Factory — a reliability-oriented agent harness for turning declarative specifications into verified, deployable services through constrained execution, durable state, and evidence-based quality gates.**

## The engineering problem

Generating service code with an LLM is easy to demo and hard to trust. The missing
part is not another prompt: it is an execution system that constrains what an agent may
do, persists every decision, binds human approval to exact artifacts, and refuses to
call a run successful unless deterministic gates prove the result works.

Service Factory turns a small declarative specification into a running, tested service
through a fixed staged pipeline:

`spec_gate → planner → human_gate → builder → verifier_repair → release_verify → dod_report`

Every run records durable checkpoints, digest-bound human approvals, tool calls, traces,
harness self-metrics and a Definition-of-Done report. Two fixtures are included:
`specs/pingpong` (HTTP + Kafka event) and `specs/echo-chain` (HTTP).

## Architecture

```mermaid
flowchart LR
    SPEC["spec.yaml<br/>declarative specification"] --> SG["spec_gate<br/>G1 validate + semantic review"]
    SG --> PL["planner<br/>plan + DoD preview"]
    PL --> HG["human_gate<br/>digest-bound approval"]
    HG --> BU["builder<br/>bounded tool loop"]
    BU --> VR["verifier_repair<br/>G3 lint/types · G4 unit · G5 integration"]
    VR -->|"failures: bounded repair"| BU
    VR --> RV["release_verify<br/>G6 build · G7 deploy · G8 smoke · G9 observability"]
    RV --> DR["dod_report<br/>report + metrics + trace"]

    subgraph RUNTIME["Reliability runtime"]
        STATE[("SQLite state<br/>checkpoints · approvals · tool ledger")]
        METRICS["Harness metrics<br/>metrics.json · metrics.prom"]
        TRACE["Redacted trace<br/>trace.jsonl"]
    end

    subgraph MODELS["Model execution"]
        SCRIPTED["scripted fixtures"]
        LIVE["OpenAI-compatible / OpenCode Go"]
    end

    SG -.-> STATE
    BU -.-> STATE
    VR -.-> STATE
    RV -.-> STATE
    DR --> METRICS
    DR --> TRACE
    SG -.-> SCRIPTED
    PL -.-> LIVE
    BU -.-> LIVE
    VR -.-> LIVE
```

`packages/harness` provides the generic staged runtime, workspace tools, durable state,
fault injection and metrics; `packages/factory` provides spec validation, planning,
generation, deterministic gates, release targets and the CLI.

## Full-cycle demo

![Service Factory full-cycle demo](docs/assets/demo-cycle.gif)

Fresh scripted `make demo` run `20261226T165523Z-pingpong-163713` (28.4s, all gates
G1–G9 pass, 0 manual edits): spec validation → digest-bound replay approval → generated
PingPong workspace → deterministic gates → local Docker/Kafka smoke → DoD evidence.

## Experimental live-model results

| Model (ID) | Run | Outcome | Wall | Calls | Tokens in / out | Repairs / schema retries | Generated tests |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| [DeepSeek V4.1 Flash](docs/live-runs/deepseek-v4.1-flash/report.md) (`deepseek-v4.1-flash`) | `20261227T152343Z-pingpong-fa4946` | pass, G1–G9, 0 edits | 551.6s | 44 | 955,888 / 72,568 | 2 / 0 | 62 unit + 2 integration |
| [Hy4.1 Flash](docs/live-runs/hy4-flash/report.md) (`hy4-flash`) | `20261227T153256Z-pingpong-e787ee` | pass, G1–G9, 0 edits | 270.6s | 26 | 446,559 / 21,562 | 1 / 0 | 18 unit + 2 integration |
| [Muse Ember 1.1](docs/live-runs/muse-ember-1.1/report.md) (`muse-ember-1.1`) | `20261227T151945Z-pingpong-b1ad02` | pass, G1–G9, 0 edits | 171.8s | 15 | 172,425 / 24,108 | 1 / 0 | 21 unit + 2 integration |

Full per-run evidence, metrics and machine-readable `summary.json` live in
[`docs/live-runs/`](docs/live-runs/README.md). Two first attempts failed and are recorded
in `summary.json` `failed_attempts` (DeepSeek V4.1 Flash: semantic spec rejection; Hy4.1
Flash: protected-file violation). The independent review of the 2026-12-26 baseline Muse
Ember 1.1 PingPong workspace is in
[`docs/live-runs/REVIEW.md`](docs/live-runs/REVIEW.md) (7/10, 10 verified findings:
1 high, 9 medium).

## Proven capabilities vs experimental hypotheses

### Proven in this repository

- **Deterministic offline path:** `make demo` runs `specs/pingpong` through all nine
  gates on `LocalTarget` with 0 manual edits (fresh run: 28.4s, 3 unit + 1 integration
  tests).
- **Fault recovery:** the offline fault suite passes 3/3 scenarios — crash/resume,
  duplicate model output and flaky tools.
- **Consecutive reproducibility:** five unattended runs from recorded approval pass 5/5
  with 0 manual edits.
- **Live model execution:** three OpenCode Go models produced passing PingPong runs
  through the same G1–G9 gates (one run per model; table above).
- **Auditable boundary:** durable SQLite state, digest-bound approvals, per-run
  reports/metrics/traces, sanitized published evidence and a clean `make scan-published`;
  `make check` passes 849 tests on this branch.
- **Independent review:** the baseline (2026-12-26) generated Muse Ember 1.1 workspace
  scored 7/10 in a medium code audit; all findings and evidence are recorded in
  `docs/live-runs/REVIEW.md`.

### Experimental hypotheses (not yet proven)

- **Generalization beyond the fixtures:** only `specs/pingpong` and `specs/echo-chain`
  are exercised; arbitrary specs and larger services remain untested.
- **Cross-model consistency and routing:** the three live runs are single samples, not a
  benchmark; stage-aware routing and fallback need multi-run evaluation.
- **Production readiness of generated code:** the 10 review findings remain open in the
  generated workspace; none were fixed or re-verified after review.
- **Operational scale and cost:** wall-clock and token figures are per-run observations;
  there is no longitudinal cost, latency or failure-rate study.

## Prerequisites

- Python 3.14 via [`uv`](https://docs.astral.sh/uv/)
- Docker with Docker Compose (the offline demo and evaluation use a local Kafka
  container and a localhost-only Docker release target)
- GNU Make and Git

Install locked dependencies:

```bash
uv sync --locked
```

No lab environment file, Kubernetes cluster, registry or model API key is required for
the offline demo.

## One-command offline demo

```bash
make demo
```

`make demo` runs the deterministic scripted PingPong pipeline against `LocalTarget`:
it generates the service, runs G1–G9 (spec, approval, lint/types, unit/integration tests,
container build, local deploy, HTTP + Kafka smoke and observability), and writes the run
report, trace and metrics under `runs/<run_id>/`. It does not modify committed files.
`make publish` regenerates all sanitized committed evidence under
`docs/runs/{pingpong,faults,consecutive}/` from fresh offline runs and scans the published
tree. `make publish-pingpong` runs only the PingPong demo publication.

- The demo imports the committed replay approval `approvals/pingpong-demo.json`, which is
  bound to the deterministic spec, plan, DoD preview, template manifest, factory version
  and local release-action scope digest. If any of these drift, the demo exits non-zero
  until the fixture is refreshed with `make record-demo-approval`.
- The demo fixture is rejected for live-mode runs; live runs always need a fresh human
  approval.
- A run that fails any gate or records manual edits exits non-zero; publication also
  refuses such reports.

Each run writes under `runs/<run_id>/`:

| File | Contents |
| --- | --- |
| `report.json` / `report.md` | DoD gate evidence, approval binding, limits, harness metrics summary, manual-edit count and overall status |
| `trace.jsonl` | Redacted structured trace events |
| `metrics.json` / `metrics.prom` | Per-run harness self-metrics summary and Prometheus textfile snapshot |
| `state.sqlite3` | Durable run state, checkpoints, approvals and tool ledger |
| `artifacts/`, `workspace/`, `evidence/` | Typed stage artifacts, generated service workspace and gate evidence |

## Published evidence

Sanitized run evidence is committed under `docs/runs/` (offline scripted) and
`docs/live-runs/` (live model runs):

| Path | Evidence |
| --- | --- |
| `docs/runs/pingpong/` | Scripted PingPong LocalTarget demo: report, DoD checklist, trace, metrics |
| `docs/runs/faults/` | Fault-injection suite: all three scenarios (crash/resume, duplicate output, flaky tool) with per-run reports/traces/metrics, `summary.json` (3/3 pass), aggregate harness metrics (`aggregate.json`, `aggregate.prom`) and `trace_summary.json` |
| `docs/runs/consecutive/` | Five consecutive unattended runs from recorded approval (`run-1`..`run-5`) with per-run reports/traces/metrics, `summary.json` (5/5 pass, 0 manual edits), aggregate harness metrics and `trace_summary.json` |
| `docs/live-runs/` | Three successful live PingPong runs on OpenCode Go (`deepseek-v4.1-flash`, `hy4-flash`, `muse-ember-1.1`): per-run reports, metrics and traces, `summary.json`, and the [code review of the Muse Ember 1.1 workspace](docs/live-runs/REVIEW.md) |

Regenerate everything from fresh offline runs with `make publish` (it stages the whole
`docs/runs/` tree on the same filesystem and swaps it into place with rollback only after
all runs, summaries and scans succeed; the swap uses two renames, so if the process is
hard-killed between them, restore the hidden `.runs.old.*` backup or rerun `make publish`).
Raw `runs/` stays local and
gitignored. Published copies pass the redaction boundary and contain no credentials,
tokens, kubeconfig material, private addresses or machine paths. `make scan-published`
scans `docs/runs/` deterministically and exits non-zero on findings. Scan the live
evidence the same way with `uv run python scripts/scan_published.py docs/live-runs`.

## Commands

| Command | Purpose |
| --- | --- |
| `make demo` | Offline scripted PingPong demo with LocalTarget (writes `runs/<run_id>/`) |
| `make publish` | Regenerate sanitized `docs/runs/{pingpong,faults,consecutive}/` from fresh offline runs plus aggregates, then scan |
| `make publish-pingpong` | Regenerate only `docs/runs/pingpong/` |
| `make scan-published` | Deterministic secret/private-address/kubeconfig/machine-path scan of `docs/runs/` |
| `make check` | Format, lint, type check, import-architecture boundary, rejection corpus, service-agnostic scans, static ratchet check and non-Docker tests (no Docker required) |
| `make ratchet` | Validate the ratchet ledger and boundary anchors, then run every referenced regression node and verify its JUnit result |
| `make eval-ratchet` | Docker-backed held-out ratchet evaluation (3 samples by default), checking deterministic outcomes and printing a per-run 2σ wall-time floor. Save with `uv run python scripts/eval_ratchet.py --json-out baseline.json`; compare with `uv run python scripts/eval_ratchet.py --baseline baseline.json`. Only `valid: true` captures are eligible, and environment metadata must match. Slowdowns beyond the pooled 2σ threshold fail; faster-beyond-noise and insufficient-sample outcomes are informational. |
| `make eval` | Docker-backed evaluation gate: `make demo`, full Docker-marked suite (echo-chain end-to-end, fault suite 3/3 + aggregate, metrics coverage, five consecutive runs, release/report/target tests) and published-tree scan |
| `make bench-gates` | Paired serial vs parallel verifier-gate benchmark on rendered `specs/pingpong` (Docker required; 3 samples by default) |
| `make test` | Run the full pytest suite (including Docker-marked tests) |
| `make docker-test` | Run only Docker-marked tests (`pytest -m docker`) |
| `make record-demo-approval` | Recompute and rewrite `approvals/pingpong-demo.json` from the deterministic PingPong digests |
| `make format` / `make lint` / `make lock` | Format, lint, refresh `uv.lock` |

GitHub Actions (`.github/workflows/ci.yml`) runs on every push and pull request with
Python 3.14, cached `uv`, locked dependencies (`uv sync --locked`), Docker available, and
executes `make check` and `make eval`; it fails on approval-fixture drift or published-tree
scan findings.

## Scripted and live modes

**Scripted mode (default)** uses deterministic model responses from
`fixtures/scripted/<scenario>/` and performs zero network calls to a model provider.
Fault scenarios add deterministic `FaultPlan` files under `fixtures/faults/` for crash
injection (including real process exit and resume), duplicate model output and flaky
tools. Select a scenario with `FACTORY_SCENARIO=<scenario>`.

**Live mode** supports two provider kinds and optional per-stage routing:

- `openai_compatible` calls an arbitrary OpenAI-compatible Chat Completions
  endpoint (`base_url` required; empty key allowed for local servers when no
  explicit `api_key_env` is set).
- `opencode` calls the OpenCode Go endpoint by default, sends the required
  `service-factory/<version>` `User-Agent` and deterministic per-run
  `x-opencode-session` headers, strips a leading `opencode-go/` model prefix,
  and requires an active `OPENCODE_API_KEY` (or configured `api_key_env`).

Existing single-provider live mode still works with:

```bash
export FACTORY_MODEL_MODE=live
export FACTORY_LLM_MODEL=<model-id>
export FACTORY_LLM_BASE_URL=<base-url>
export FACTORY_LLM_API_KEY=<your-key>
uv run factory run specs/echo-chain
```

To select OpenCode Go for legacy single-provider live mode, set
`FACTORY_LLM_PROVIDER=opencode`, `FACTORY_LLM_MODEL=<model-id>` and
`OPENCODE_API_KEY=<your-key>` (the Go base URL is the default; an optional
`FACTORY_LLM_BASE_URL` overrides it).

For stage-aware routing, define providers and per-stage default/ordered fallback
chains in `config/factory.toml` (or with the `FACTORY_MODEL_ROUTE_*` overrides)
and configure providers with environment-variable names, never literal keys.
A routed call tries the next target only when a target is unavailable; schema
errors are retried by the model-call path and never trigger fallback. The stage
route chain is part of the model request identity, so route changes invalidate
committed response reuse on fresh and resumed runs. Run configuration stores
only provider kinds and route chains, never base URLs or keys. See
[`docs/model-routing.md`](docs/model-routing.md) for the full configuration
reference, fallback semantics, OpenCode Go header/session behavior and metrics
labels.

**Key ownership:** provide your own OpenCode Go/Console or OpenAI-compatible
key through the environment. Never commit keys or put them in TOML. Do not use
this factory as a shared gateway for third-party keys, resell or share
credentials, or attempt to obtain OpenCode free-model access through an API key
(OpenCode serves free chat models only inside its own client and restricts
Go/Console keys to your own internal use under its Terms of Use).

Live mode requires fresh approval via `--by`, never the demo replay fixture. The
Kubernetes release target additionally needs environment configuration for the registry,
GitOps repository, Argo CD and Kafka; those values belong in a local untracked env file
(see `.env.example` for variable names) and are never committed. `LocalTarget` is the
offline/CI target; the live Kubernetes path is optional and lab-specific.

## Approval workflow

The pipeline stops at the human gate with status `paused_for_approval` after spec
validation and planning. The approval binds the normalized spec, plan, DoD preview,
template manifest digest, factory version and release-action scope digest. The scope
digest covers the target kind, the actions that target will take and the
action-relevant target parameters. The local target has no scoped parameters. The
Kubernetes target builds and pushes an image, commits and pushes the GitOps branch,
reads Argo CD status, waits for readiness, and runs smoke and observability checks.
Its scope covers registry, BuildKit, GitOps, Argo CD and kubeconfig settings, plus a
digest of `KAFKA_BOOTSTRAP_SERVERS` for Kafka smoke checks. Only the canonical scope
digest is stored in the approval. Verification checks the approval artifact against
the committed checkpoint. Changing the target kind or any scoped Kubernetes parameter
after approval requires fresh human approval; replay, verification and resume reject
the stale approval with `approval_digest_mismatch` before mutating the workspace or
releasing anything.

```bash
uv run factory run specs/pingpong
uv run factory approve <run-id> --by "Your Name" --note "approved"
uv run factory run --resume <run-id>
```

Other CLI commands: `factory validate <spec-folder>` (spec check only),
`factory reject <run-id> --by "Your Name"`, `factory approve <run-id> --from-artifact
approvals/pingpong-demo.json` for recorded replay approvals, and
`factory verify-approval <run-id>` (non-mutating digest check).

## Resilience and metrics

The harness supports durable resume, pending tool-call reconciliation, duplicate tool
call suppression, bounded repair loops, context-budget selection and compaction, and
offline fault injection. Green G3–G5 verifier evidence is reused only when the latest
stored result matches the current gate input identity (gate definition, workspace source
manifest including file permissions, gate environment and runtime tool versions) and
its evidence artifacts still match. Workspaces with source symlinks, changed inputs,
failed gates or missing/tampered referenced evidence force a rerun. Every
allowed run writes `metrics.json` and `metrics.prom` with
bounded-label families covering stages, model calls, tools, checkpoints/resumes, context,
limits, repairs, human-gate pause/decisions, fault injections and run outcomes. Cross-run
aggregates (`aggregate.json`, `aggregate.prom`, `trace_summary.json`) keep bounded labels
and omit run identifiers from Prometheus labels. Per-run identifiers remain only in
per-run artifacts.

The rendered integration contract test validates HTTP response/problem schemas with
formats and Kafka topic/key/envelope schema/DoD matches from spec-derived expectations,
driving the FastAPI app through `httpx.ASGITransport` with its lifespan; G5 requires the
exact factory-owned node
`tests.integration.test_contract::test_http_kafka_event_contract_schema` to pass and
records it in the `contract_test_nodes` gate facts. The test starts at Kafka offsets
captured before the smoke request and requires a correlated key or a run marker carried
from the request into a DoD check. Resume rejects an existing workspace whose
contract test does not match the current factory render. This check is byte-exact, so a
workspace rendered by an earlier factory revision with different generated contract-test
bytes is rejected with `resume_state_invalid` without mutating state; recover by starting
a fresh `factory run <spec>` and approving it again rather than resuming the old run.

### Parallel verifier gates

G3 (static quality), G4 (unit tests) and G5 (integration tests) run concurrently from one
verified workspace snapshot, each in its own room under
`run_dir/.gate-rooms/<gate_id>/<service_name>`. Gate input identity and reuse eligibility
are unchanged: digests still use the canonical workspace, gate definition and gate
environment, so serial and parallel runs share reuse keys and stored passes
interchangeably. Evidence is finalized in deterministic G3→G4→G5 order, and each gate is
committed (evidence JSON then `gate_evidence` row, or `gate_reused` trace) as soon as it
is ready in that order; a completed G3/G4 stays durable while G5 is still running.

Rooms are prepared from the snapshot's manifest entries only (paths, contents and modes,
empty directories, canonical workspace basename) and contain none of the excluded or
volatile locations. They isolate ordinary cwd-relative writes made by gate tests, so one
gate cannot mutate another gate's inputs or the canonical workspace; they are not an OS
security sandbox (gate code still runs as the same user and could deliberately follow
absolute or parent-relative paths). A workspace with symlinks or an incomplete scan, or a
failed room preparation (for example an external change between snapshot and copy), falls
back to the unchanged serial loop.

Measured on 2026-12-27 on the Linux host running the benchmark, on the rendered
`specs/pingpong` workspace with default scripted builder writes and Docker/Kafka, 3 paired
samples with a fresh run directory and store per sample
(`uv run python scripts/bench_gates.py --samples 3`, Docker required):

| gate | serial sample range | parallel sample range |
| --- | --- | --- |
| G3 static quality | 0.15-0.16 s | 0.16 s |
| G4 unit tests | 0.23-0.24 s | 0.24-0.25 s |
| G5 integration tests | 8.37-8.97 s | 8.45-9.00 s |
| total gate phase | 8.78-9.37 s | 8.47-9.02 s |

The saving is G3+G4 overlapping the G5 critical path: 0.23-0.40 s per gate phase (from
unrounded times, median 0.32 s), positive in all three pairs — about 3-4% of the gate
phase and about 1% (0.8-1.4%) of a fresh 28.4 s demo run. The ceiling in this fixture is
G3+G4 because G5 dominates; the relative saving grows with more unit tests or a faster
external Kafka broker. Run
`make bench-gates` (or `uv run python scripts/bench_gates.py --samples N`) to reproduce:
it prints per-sample per-gate and total wall times plus per-pair saving and
median/min/max, and exits non-zero if any gate fails or a requested parallel sample
falls back to the canonical workspace instead of isolated gate rooms.

### Ratchet lessons

Every recorded failure class is pinned to the layer that owns it in the versioned,
human-curated ledger `ratchet/lessons.yaml`. Each lesson maps a failure class to one
owning layer (`harness`, `harness_memory`, `loop` or `graph`), a one-line rule, the
production `module:symbol` enforcement points, existing non-Docker regression pytest
nodes and held-out fixture slugs; lessons touching a verifier, evidence or approval
boundary also carry that boundary tag. The ledger records rules, not prompts or
transcripts: there is no runtime lesson injection, autonomous lesson generation or
prompt-only advice.

The checker (`service_factory.ratchet`, run by `scripts/check_ratchet.py`) is read-only
and additive-only: it has no write, waive, downgrade, skip or relax operation. `make
check` runs the static check, which validates the schema, required lesson IDs and
classifications, coverage of all four layers, importable production enforcement symbols
and regression nodes that exist, are not Docker-marked and are not skipped or xfailed.
Hard-coded anchors in package source (`REQUIRED_LESSONS`, `REQUIRED_BOUNDARY_CANARIES`
and `REQUIRED_BOUNDARY_ENFORCEMENT`) pin every required lesson's ID, failure class and
layer, and require each verifier/evidence/approval boundary's canary regression nodes
and enforcement symbols to appear across lessons tagged with that boundary; every lesson
must still have valid non-empty enforcement and regression lists. Removing or
reclassifying a required lesson, dropping a required canary or enforcement symbol, or
emptying a list fails the check. `make ratchet` additionally runs every
unique regression node through pytest with a temporary JUnit XML file and fails unless
each requested node executed and passed.

The ledger includes the previously deferred symlinked-workspace-root manual-edit
lesson (`symlinked-workspace-root-manual-edits`, failure class
`symlinked-root-false-manual-edits`, layer `loop`, boundary `evidence`):
`compute_manual_edits` resolves only the workspace root link before scanning the
canonical non-volatile manifest, so attributed files are not reported missing through a
symlinked root while a real edit is still detected. Inner symlinks remain untraversed
and fail-closed, and gate reuse still refuses a symlinked workspace root. The deferred
cleanup batch also records `gate-room-unreadable-cleanup` (mode-000 stale room
directories are cleaned through verified descriptors without following links),
`contract-correlation-requires-marker-or-capture` (a captureless fixed DoD key fails
closed without marker or capture-derived correlation), and `contract-dod-key-groups`
(distinct-key Kafka DoD checks consume one record per key group and reuse an already
matched record for unkeyed checks). The level-5 residual cleanup TOCTOU windows
(create-to-open and verify-to-rmdir races) remain parked and are not ledger lessons until
an enforced fix and passing regression exist; they are known residual risks, not active
rules. POSIX exposes no unprivileged descriptor-atomic directory create or remove, so
these windows require the run directory to be factory-controlled rather than shared with
a concurrent same-user actor.

### Held-out ratchet evaluation

Measured on 2026-12-27 on the Linux host running the evaluation, on the rendered
scripted `pingpong`, `echo-chain` and `fault-suite` fixtures with `LocalTarget` and
Docker/Kafka, 3 samples (`make eval-ratchet`, i.e.
`uv run python scripts/eval_ratchet.py --samples 3`, Docker required):

| fixture / scenario | deterministic passes | wall median | wall min | wall max | 2σ noise floor |
| --- | ---: | ---: | ---: | ---: | ---: |
| `pingpong` | 3/3 | 22.298 s | 22.089 s | 28.476 s | 7.257 s |
| `echo-chain` | 3/3 | 33.423 s | 31.809 s | 33.445 s | 1.877 s |
| `fault-suite`: crash/resume | 3/3 | 22.425 s | 22.372 s | 23.443 s | 1.207 s |
| `fault-suite`: duplicate output | 3/3 | 23.736 s | 23.334 s | 23.741 s | 0.467 s |
| `fault-suite`: flaky tool | 3/3 | 21.904 s | 21.718 s | 21.985 s | 0.274 s |

The deterministic outcome vector — overall status, ordered G1–G9 gate statuses,
manual-edit count, verification report status/repair attempts/stop reason and all
counter-type metric samples with labels and values — was identical in 3/3 samples for
every fixture and scenario, with every run passing G1–G9 with zero manual edits, zero
repair attempts and zero limit hits. The printed per-run 2σ floor is twice the
sample standard deviation of that run's wall times. The baseline comparison
instead compares mean wall times against a 2σ threshold pooled from both runs.
Slowdowns beyond the pooled threshold fail; faster results beyond it and
insufficient samples are reported informationally without failing. Deterministic
counters are compared exactly across samples. Save a new baseline
with `uv run python scripts/eval_ratchet.py --json-out baseline.json`, then compare
with `uv run python scripts/eval_ratchet.py --baseline baseline.json`. The report
records the persisted run status and requires both it and the resume CLI to say
`completed`. Only captures marked `valid: true` can serve as baselines; recapture
older JSON files that lack this validity record.

## Publishing and profile link

The repository is self-contained and publish-ready. To publish it:

1. Create the public GitHub repository and push this checkout.
2. Add a link to the repository in the GitHub profile README, for example:

   ```markdown
   - [Service Factory](https://github.com/aleserche/service-factory) — spec-to-service
     golden-path factory with an offline reproducible demo, fault-injection suite and
     published DoD/metrics evidence.
   ```

3. Run `make check` and `make eval` locally (or via the CI workflow) and confirm
   `make scan-published` is clean.

## Repository layout

- `packages/harness` — generic staged-pipeline runtime, tools, state, faults, metrics
- `packages/factory` — spec validation, planner/generator, gates, release targets, CLI
- `ratchet/` — versioned ratchet lessons ledger binding failure classes to layers,
  enforcement symbols, regression nodes and held-out fixtures
- `specs/`, `fixtures/`, `approvals/` — service fixtures, scripted/fault fixtures and the
  recorded demo approval
- `scripts/` — demo, evaluation and publication automation
- `docs/runs/` — sanitized offline published evidence
- `docs/live-runs/` — live model run evidence, summary and code review
- `docs/assets/` — README demo animation
- `contracts/` — JSON schemas and digest vectors

## License

MIT — see [LICENSE](LICENSE).
