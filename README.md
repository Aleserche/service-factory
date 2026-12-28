# Service Factory

**Reliable software generation with budget LLMs.**

An experimental software factory that turns declarative specifications into verified, deployable services through constrained agent execution, deterministic quality gates, and durable workflows.

Built primarily with DeepSeek Flash to explore how far disciplined harness engineering can compensate for limited model capabilities.

![Python 3.14](https://img.shields.io/badge/Python-3.14-blue) ![License MIT](https://img.shields.io/badge/license-MIT-blue) ![Status](https://img.shields.io/badge/status-experimental-orange)

![Service Factory full-cycle demo](docs/assets/demo-cycle.gif)

Fresh scripted demo: 28.4 seconds, all nine gates passed, zero manual edits. No model API key required.

## Research hypothesis

Reliable software generation does not necessarily require frontier models. Service Factory investigates whether constrained execution, deterministic verification, durable state, and systematic failure elimination can make inexpensive models viable for software engineering.

The objective is to maximize verified engineering outcomes per dollar, not model intelligence. This is a research objective, not an established economic result.

## Engineering principles

- **Verification over trust:** model output is a proposal; deterministic gates decide whether it meets encoded requirements.
- **Constraints over instructions:** critical invariants are enforced by code rather than prompt compliance alone.
- **Durability over session continuity:** persisted checkpoints and tool ledgers support controlled recovery.
- **Bounded autonomy:** explicit permissions, budgets and digest-bound human approvals.
- **Failures become constraints:** observed failure classes become executable regression checks.
- **Economics as an engineering metric:** evaluate verified outcomes against token consumption, time and, when available, cost.

## Experimental results

### Live models — December 28, 2026

| Model | Gates | Wall time | Input / output tokens | Repairs |
| --- | --- | ---: | ---: | ---: |
| [Muse Ember 1.1](docs/live-runs/muse-ember-1.1/report.md) | 9/9 | 166.0s | 475,222 / 28,358 | 1 |
| [Hy4.1 Flash](docs/live-runs/hy4-flash/report.md) | 9/9 | 392.8s | 597,799 / 35,285 | 1 |
| [DeepSeek V4.1 Flash 1214](docs/live-runs/deepseek-v4.1-flash/report.md) | 9/9 | 800.8s | 1,531,031 / 94,644 | 1 |

Three successful attempts out of eleven in the 2026-12-28 Docker-VM series on the PingPong fixture via OpenCode Go (earlier 2026-12-27 reruns are archived under `docs/live-runs/archive/2026-12-27/`). All successful runs required fresh human approval and zero manual code edits. Failed attempts included semantic review rejections/false positives, model access 403, old token limits, and protected-file violations fixed by planner identifier constraints.

Token figures cover successful attempts only and are measured provider usage for 2026-12-28; these are preliminary observations, not a statistically significant benchmark or a complete cost comparison.

An independent blind review of these three services scored them 6.5, 6.3 and 6.2 and
rejected all three (0/3 Accepted). The original verdicts remain unchanged; the
systemic generator findings and prepared live re-evaluation protocol are documented in
the [M01 remediation record](docs/research/m01/remediation/README.md).

### M01 parallel live re-evaluation — December 28, 2026

Post-remediation re-evaluation on factory commit `a0bbe78db08181f44c2cc524843445c4880f2411`:
three live attempts ran concurrently on the dedicated Docker VM and all three passed
G1–G9 with zero manual edits. Independent blinded review under the unchanged rubric
accepted two of three services (DeepSeek V4.1 Flash 1214 **7.0 Accepted**, Hy4.1 Flash
**7.2 Accepted**; Muse Ember 1.1 **6.8 Rejected** with one High finding), improving mean
quality from 6.33 to 7.00. Generation-only estimated cost was `$0.078778409` total
(`$0.026259` per attempt, `$0.039389` per accepted service); actual charges and reviewer
monetary cost are unavailable. Results remain single-attempt research evidence with a
documented inter-rater severity disagreement and new shared-generator findings; original
M01 verdicts stay Rejected.
[Re-evaluation report](docs/research/m01-reevaluation/SUMMARY.md) ·
[run evidence](docs/live-runs/m01-reevaluation/README.md)

### M02 — Acceptance reliability & verification (research)

Post-M01 research and factory remediation on branch `m02-acceptance-reliability`:
three independent blinded reviewers adjudicated the shared worker-pool/probe starvation
finding as **High** under the documented operational assumptions, so the separate
adjudicated acceptance cohort is **0/3 Accepted** while historical M01 verdicts remain
unchanged (original 2/3 Accepted; historical records untouched). M02 adds rubric
v2.0.1 with calibration fixtures, independent agreement evidence, deterministic
reproduction, fixes and mutation-tested constraints for NEW-01…08 and residual M01-F05,
real-broker exactly-one verification, review-reuse ADR/threat-model/PoC (research only)
and acceptance-economics methodology. No new live generation attempts were run and no
review reuse was integrated into production acceptance.
[Research index](docs/research/m02/README.md) ·
[Adjudication](docs/research/m02/ADJUDICATION_REPORT.md) ·
[Findings/RCA](docs/research/m02/FINDINGS_AND_RCA.md)

[Full live-run evidence](docs/live-runs/README.md) · [Machine-readable summary](docs/live-runs/summary.json)

### Reproducible offline evidence

| Evaluation | Reported result |
| --- | --- |
| Scripted full-cycle demo | G1–G9 pass, 28.4s |
| Consecutive runs | 5/5 pass, zero manual edits |
| Fault injection | 3/3 pass: crash/resume, duplicate output, flaky tools |
| Held-out scripted evaluation | 3/3 samples per fixture/scenario, identical deterministic outcomes |
| Factory checks | 849 tests reported passing in the December 27 snapshot |

[Published offline evidence](docs/runs/) · [Independent baseline code review](docs/live-runs/REVIEW.md)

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

## Engineering ratchet

The factory improves through executable constraints rather than accumulating prompt instructions.

```mermaid
flowchart LR
    F[Observed failure] --> C[Failure classification]
    C --> L[Owning architecture layer]
    L --> E[Executable enforcement]
    E --> R[Regression verification]
```

The human-curated [lesson ledger](ratchet/lessons.yaml) binds failure classes to owning layers, production enforcement symbols, mandatory regression tests and held-out fixtures. Required lessons and boundary anchors are checked by code; `make ratchet` verifies that referenced tests actually execute and pass.

There is no autonomous lesson generation or runtime prompt injection. Known residual risks remain documented rather than being represented as enforced fixes.

## Quick start

Requires Python 3.14 via [uv](https://docs.astral.sh/uv/), Docker with Compose, GNU Make and Git.

```bash
uv sync --locked
make demo
```

The scripted demo generates a service, verifies it, builds a container, deploys locally and runs HTTP/Kafka smoke checks. It writes reports, metrics, traces and durable state under `runs/<run_id>/`.

No model API key, Kubernetes cluster or registry is required. Scripted mode uses recorded model responses, not live inference. Live mode supports OpenAI-compatible endpoints and OpenCode Go, with optional stage-aware routing and fresh human approval.

```bash
make check
make ratchet
make eval
make publish-pingpong
```

Scripted and live modes are documented in the [engineering guide](docs/engineering-guide.md);
the Approval workflow and `LocalTarget` release path use the same guide and the
[model routing reference](docs/model-routing.md). Parallel live runs on the dedicated
Docker VM and their Grafana metrics are covered in the [Docker VM runs guide](docs/docker-vm-runs.md).
Published offline evidence lives under
[`docs/runs/pingpong/`](docs/runs/pingpong/), and the source repository is
[github.com/aleserche/service-factory](https://github.com/aleserche/service-factory).

## Limitations

- Live evaluation currently covers PingPong only; larger services and arbitrary specifications remain untested.
- Scripted reproducibility is not evidence of live-model reproducibility.
- Passing G1–G9 does not establish production readiness. The December 26 baseline Muse workspace received 7/10 in an independent review (one high and nine medium findings); those findings remain open in that workspace.
- Full economic accounting, repeated live trials and routing effectiveness remain research questions.
- Gate rooms isolate ordinary relative writes, not malicious same-user code. They are not an OS security sandbox.

## Documentation

- [Engineering and operations guide](docs/engineering-guide.md) — commands, approval workflow, runtime semantics, verifier isolation, ratchet, benchmarks and publication.
- [Model routing](docs/model-routing.md) — providers, configuration and fallback semantics.
- [Docker VM runs and Grafana metrics](docs/docker-vm-runs.md) — dedicated Proxmox VM, wrapper commands, explicit approval, `factory_run_*` metrics and dashboard.
- [Economic observability](docs/economics/README.md) — metrics specification, dictionary,
  pricing model, gap analysis, ADRs and known limitations.
- [Historical live-run economics](docs/live-runs/economics/README.md).
- [Offline evidence](docs/runs/) and [live evidence](docs/live-runs/README.md).
- [Independent review](docs/live-runs/REVIEW.md).

## Repository layout

- `packages/harness` — staged runtime, tools, state, faults and metrics.
- `packages/factory` — specification, planning, generation, gates, release targets and CLI.
- `ratchet/` — executable lesson ledger.
- `specs/`, `fixtures/`, `approvals/` — specifications and reproducible scenarios.
- `contracts/` — schemas and digest vectors.
- `scripts/`, `docs/` — evaluation automation and evidence.

## License

MIT — see [LICENSE](LICENSE).
