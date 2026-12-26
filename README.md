# Service Factory

Service Factory turns a small declarative service specification into a running,
tested service through a fixed staged pipeline:

`spec_gate → planner → human_gate → builder → verifier_repair → release_verify → dod_report`

It records durable checkpoints, digest-bound human approvals, tool calls, traces,
harness self-metrics and a Definition-of-Done report for every run. Two fixtures are
included: `specs/pingpong` (HTTP + Kafka event) and `specs/echo-chain` (HTTP).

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
  bound to the deterministic spec, plan, DoD preview, template manifest and factory
  version. If any of these drift, the demo exits non-zero until the fixture is refreshed
  with `make record-demo-approval`.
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

Sanitized run evidence is committed under `docs/runs/`:

| Path | Evidence |
| --- | --- |
| `docs/runs/pingpong/` | Scripted PingPong LocalTarget demo: report, DoD checklist, trace, metrics |
| `docs/runs/faults/` | Fault-injection suite: all three scenarios (crash/resume, duplicate output, flaky tool) with per-run reports/traces/metrics, `summary.json` (3/3 pass), aggregate harness metrics (`aggregate.json`, `aggregate.prom`) and `trace_summary.json` |
| `docs/runs/consecutive/` | Five consecutive unattended runs from recorded approval (`run-1`..`run-5`) with per-run reports/traces/metrics, `summary.json` (5/5 pass, 0 manual edits), aggregate harness metrics and `trace_summary.json` |

Regenerate everything from fresh offline runs with `make publish` (it stages the whole
`docs/runs/` tree on the same filesystem and swaps it into place with rollback only after
all runs, summaries and scans succeed; the swap uses two renames, so if the process is
hard-killed between them, restore the hidden `.runs.old.*` backup or rerun `make publish`).
Raw `runs/` stays local and
gitignored. Published copies pass the redaction boundary and contain no credentials,
tokens, kubeconfig material, private addresses or machine paths. `make scan-published`
scans `docs/runs/` deterministically and exits non-zero on findings.

## Commands

| Command | Purpose |
| --- | --- |
| `make demo` | Offline scripted PingPong demo with LocalTarget (writes `runs/<run_id>/`) |
| `make publish` | Regenerate sanitized `docs/runs/{pingpong,faults,consecutive}/` from fresh offline runs plus aggregates, then scan |
| `make publish-pingpong` | Regenerate only `docs/runs/pingpong/` |
| `make scan-published` | Deterministic secret/private-address/kubeconfig/machine-path scan of `docs/runs/` |
| `make check` | Format, lint, type check, import-architecture boundary, rejection corpus, service-agnostic scans and non-Docker tests (no Docker required) |
| `make eval` | Docker-backed evaluation gate: `make demo`, full Docker-marked suite (echo-chain end-to-end, fault suite 3/3 + aggregate, metrics coverage, five consecutive runs, release/report/target tests) and published-tree scan |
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

**Live mode** uses the OpenAI-compatible adapter. Set at least:

```bash
export FACTORY_MODEL_MODE=live
export FACTORY_LLM_MODEL=...
export FACTORY_LLM_BASE_URL=...
export FACTORY_LLM_API_KEY=...
uv run factory run specs/echo-chain
```

Live mode requires fresh approval via `--by`, never the demo replay fixture. The
Kubernetes release target additionally needs environment configuration for the registry,
GitOps repository, Argo CD and Kafka; those values belong in a local untracked env file
(see `.env.example` for variable names) and are never committed. `LocalTarget` is the
offline/CI target; the live Kubernetes path is optional and lab-specific.

## Approval workflow

The pipeline stops at the human gate with status `paused_for_approval` after spec
validation and planning. The approval binds the normalized spec, plan, DoD preview,
template manifest digest and factory version.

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
offline fault injection. Every allowed run writes `metrics.json` and `metrics.prom` with
bounded-label families covering stages, model calls, tools, checkpoints/resumes, context,
limits, repairs, human-gate pause/decisions, fault injections and run outcomes. Cross-run
aggregates (`aggregate.json`, `aggregate.prom`, `trace_summary.json`) keep bounded labels
and omit run identifiers from Prometheus labels. Per-run identifiers remain only in
per-run artifacts.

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
- `specs/`, `fixtures/`, `approvals/` — service fixtures, scripted/fault fixtures and the
  recorded demo approval
- `scripts/` — demo, evaluation and publication automation
- `docs/runs/` — sanitized published evidence
- `contracts/` — JSON schemas and digest vectors

## License

MIT — see [LICENSE](LICENSE).
