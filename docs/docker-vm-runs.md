# Docker VM runs and Grafana metrics

Service Factory can run full pipelines (G1–G9 through `LocalTarget`) on a dedicated
Proxmox Docker VM, with several live models running in parallel and per-run metrics
visible in the home-lab Prometheus/Grafana stack.

## Architecture

- **Dedicated VM:** `factory-docker` (VMID 305 in the lab) runs Ubuntu 26.04 with
  4 vCPU, 8 GiB RAM and a 60 GiB disk, using DHCP (`<vm-ip>`). Docker CE 29.1.3 and
  Compose 2.40.3 are installed; Docker starts at boot. The cluster is used only for
  observability and is not in the run path.
- **Runner containers:** the wrapper builds a runner image from
  `deploy/docker-vm/Dockerfile` (Python 3.14, locked environment, Docker CLI and
  Compose plugin) tagged `service-factory-runner:<12-char git revision>`. Each phase
  runs the existing CLI inside a short-lived container with `--network host`,
  `/var/run/docker.sock`, `/srv/factory/runs:/runs` and read-only
  `/srv/factory/config:/factory-config`. Containers set `FACTORY_RUNS_DIR=/runs` and
  run the existing CLI with `LocalTarget`; no pipeline or gate semantics change.
- **Per-run isolation:** `LocalTarget` derives the run workspace, SQLite state,
  Compose project `sf-<service>-<hash>` and image tag from the run id, and allocates
  localhost ports by ephemeral free-port selection. Concurrent runs therefore do not
  share service containers, Kafka or ports. No release lock is needed. Runner
  containers are named `sf-run-<model-slug>-<hex>` for phase 1,
  `sf-approve-<run_id>` for approval, and `sf-resume-<run_id>` for resume.
- **Human approval stays explicit:** `run` stops at the human gate
  (`paused_for_approval`). A person then runs `approve <run_id> --by <name>`; the
  wrapper records the digest-bound approval in a short container without the Docker
  socket, and only after approval succeeds starts a detached `factory run --resume`
  container (`--no-resume` skips that). The wrapper never invents an approver and
  never auto-approves.
- **Run metadata:** after phase 1, the wrapper parses the run id and stores
  `run_id`, `model`, `spec_folder` and `image` in `/srv/factory/meta/<run_id>.json`.
  Approve, resume and status use that metadata so every phase keeps the same model,
  spec and image.
- **Live provider:** live runs use the single-provider `opencode` contract with an
  explicit model id. Every container gets `FACTORY_MODEL_MODE=live`,
  `FACTORY_LLM_PROVIDER=opencode`, `FACTORY_LLM_MODEL=<id>` and a blank
  `FACTORY_LLM_BASE_URL` (OpenCode Go default). Routed multi-provider configurations
  are out of scope for the wrapper.

## VM provisioning and Docker daemon

The VM is cloned from the lab template through `scripts/home-lab proxmox
clone-template ... --dry-run` then `--confirm` (see the home-lab repository); the
home-lab CLI has no VM delete operation.

`/etc/docker/daemon.json` on the VM contains:

```json
{
  "registry-mirrors": ["https://mirror.gcr.io"],
  "features": {"containerd-snapshotter": false}
}
```

- `registry-mirrors` mitigates slow Docker Hub pulls in the lab.
- `features.containerd-snapshotter: false` keeps the `overlay2` image store. Docker 29
  defaults to the containerd image store, which cAdvisor v0.52.1 cannot map into
  container metrics (`missing overlayfs layerdb mount-id`). Switching the image store
  is required for `sf-*` container series to appear in Prometheus. Changing it clears
  existing VM images, so rebuild/re-pull the runner and base images afterward.

Directory layout on the VM:

| Path | Purpose |
| --- | --- |
| `/srv/factory/repo` | repo rsynced by `deploy` (excludes `.git`, `.venv`, `runs`, caches, `docs/superpowers`) |
| `/srv/factory/runs` | bind-mounted at `/runs`; run artifacts, state and workspaces persist here |
| `/srv/factory/config` | optional non-secret `pricing.json`, `acceptance.json` and `factory.live.toml`, bind-mounted read-only at `/factory-config` |
| `/srv/factory/meta` | per-run JSON metadata (`<run_id>.json`) |
| `/etc/factory` | secrets directory, owned by the SSH login user with mode `0700` |

### Secrets contract

The owner creates `/etc/factory/secrets.env` on the VM with mode `0600`, owned by the
SSH login user (e.g. `ubuntu`), containing only secret variables:
`OPENCODE_API_KEY` and optionally `FACTORY_LLM_API_KEY`. Docker CLI runs as that login
user over SSH and reads the file on the VM to pass it with `--env-file`; it is never
bind-mounted, and the wrapper never reads or prints it. The wrapper refuses
run/approve/resume if the file is missing.

Because a non-root login user cannot create `/etc/factory` under root-owned `/etc`,
create the directory and file with privileged setup that preserves confidentiality
and makes them readable by the login user:

```bash
sudo install -d -m 0700 -o ubuntu -g ubuntu /etc/factory
sudo install -m 0600 -o ubuntu -g ubuntu /dev/null /etc/factory/secrets.env
sudo -u ubuntu "${EDITOR:-vi}" /etc/factory/secrets.env
```

Substitute the actual SSH login user if it is not `ubuntu`. The directory stays
`0700` and the file `0600`, both owned by that user, so Docker CLI can read the file
while other users cannot.

Optional non-secret catalogs live in `/srv/factory/config/`:

- `pricing.json` — when present, the wrapper sets
  `FACTORY_PRICING_FILE=/factory-config/pricing.json`; without it, cost is
  unavailable and cost metrics/panels stay empty.
- `acceptance.json` — when present, sets
  `FACTORY_ACCEPTANCE_FILE=/factory-config/acceptance.json`.
- `factory.live.toml` — when present, the wrapper automatically exports
  `FACTORY_CONFIG=/factory-config/factory.live.toml` for live runner containers
  (phase-1, approve and resume), so each phase loads the tracked example config
  `config/factory.live.toml` with increased live limits (for example
  `max_tokens=7000000`, builder `max_tokens=3000000`, `model_call_timeout_s=480`).
  When omitted, containers fall back to the default `config/factory.toml`.

Each phase reads the current files. Economics artifacts record the pricing catalog's
version/source; the acceptance file has no version or hash recorded.

The semantic review and planner structured-output cap is 32768 tokens (up from 8192)
so reasoning models can finish their JSON response instead of truncating.

### Runner image build notes

The runner image (`deploy/docker-vm/Dockerfile`) uses `FROM python:3.14-slim`,
installs the Docker CLI and Compose plugin from Docker's Debian apt repository, then
pip-installs `uv==0.14.0` and runs `uv sync --locked` against PyPI. The first build on
a fresh VM therefore needs network access to Docker Hub (for `python:3.14-slim`),
Docker's apt repository and PyPI; it does not clone from GitHub. If a pull or package
download times out transiently, retry `deploy` (or pre-pull `python:3.14-slim` on the
VM).

When a pipeline later builds the generated service itself, that service's template
uses `ghcr.io/astral-sh/uv:python3.14-bookworm-slim`; if ghcr.io is slow, retry or
pre-pull that base image on the VM.

## Workstation wrapper

`scripts/factory_vm.py` (backed by `service_factory.vm_runner`) drives the VM over
SSH and rsync. Set the untracked VM host and optionally the Pushgateway URL:

```bash
export FACTORY_VM_HOST=ubuntu@<vm-ip>
export FACTORY_PUSHGATEWAY_URL=http://<k8s-node>:30991   # optional
```

Commands:

```bash
uv run python scripts/factory_vm.py deploy
uv run python scripts/factory_vm.py run SPEC --model ID [--model ID ...]
uv run python scripts/factory_vm.py approve RUN_ID --by NAME [--note TEXT] [--no-resume]
uv run python scripts/factory_vm.py resume RUN_ID
uv run python scripts/factory_vm.py status [RUN_ID]
uv run python scripts/factory_vm.py logs RUN_ID [-f]
```

- `deploy` creates `/srv/factory/{runs,config,meta}`, rsyncs the repo to
  `/srv/factory/repo`, builds `service-factory-runner:<12-char git HEAD>` on the VM,
  and starts/updates the VM monitoring Compose stack (`deploy/docker-vm/monitoring.compose.yaml`).
- `run` validates that `SPEC` is a repo-relative path inside the deployed image
  (e.g. `specs/pingpong`), rejects invalid or duplicate model ids, and starts one
  phase-1 container per model concurrently. It waits for each to exit at the human
  gate or fail, prints a `model`, `run_id`, `status` table, and writes metadata. One
  failing model is reported without hiding the others; the command returns non-zero
  if any model failed.
- `approve` validates run id, approver and note, reads the run metadata, runs
  `factory approve <run_id> --by NAME --note TEXT` in a short container using the
  recorded model/image, and by default launches detached `sf-resume-<run_id>`.
- `resume` starts the detached resume container from recorded metadata.
- `status` lists runs or shows one run's metadata, persisted status from
  `economics.json`, and `docker ps` state of the resume container.
- `logs` streams `docker logs` of `sf-resume-<run_id>` (`-f` follows incrementally);
  phase-1 containers run with `--rm` and are gone after they exit.
- `FACTORY_PUSHGATEWAY_URL` is optional; when unset, no push env var is passed and
  export is a no-op. When set, it is passed to phase-1, approve and resume
  containers.

`deploy` is repeatable and does not require the VM to have GitHub access. Model and
spec metadata stay on the VM; no credentials or host settings are committed.

## Metrics

### Per-run `factory_run_*` snapshots

After `run`, `validate`, `approve` or `resume` finalization writes economics, the CLI
optionally renders the run's current `economics.json` into deterministic Prometheus
text and pushes it to Pushgateway grouping `job=factory-run`,
`run_id=<run_id>`. Each phase replaces the same group, so a run has one current
snapshot instead of duplicate phase series. All families are snapshot gauges with
`run_id`, `model` and `spec` labels (extras are bounded stage/gate/outcome/
measurement labels):

| Family | Labels / meaning |
| --- | --- |
| `factory_run_info` | value `1`; `mode`, `status`, `success`, `acceptance_status`, `physical_request_count_status`, `factory_version` |
| `factory_run_wall_clock_seconds` | `measurement` |
| `factory_run_stage_time_seconds` | `stage`, `kind` (`wall_clock`, `model_api`, `tool`, `gate`), `measurement` |
| `factory_run_parallel_overlap_seconds` | `measurement` |
| `factory_run_tokens` | `scope` (`run`/`stage`), `stage` (`all` for run scope), `token_kind` (`input`, `output`, `cached_input`, `cache_write`, `reasoning`), `measurement` |
| `factory_run_api_requests` | `scope`, `stage`, `outcome` (physical provider requests) |
| `factory_run_logical_calls` | `scope`, `stage` |
| `factory_run_repairs`, `factory_run_schema_retries`, `factory_run_manual_interventions` | outcome counts |
| `factory_run_gate_status` | value `1`; `gate` (`G1`–`G9`), `status` |
| `factory_run_caf` | only when available; `measurement`, `basis` (`caf`/`caf_proxy`) |
| `factory_run_cost_usd` | only when cost is available; per-stage series and the run total with `stage="all"`, `measurement` |

Semantics:

- `model` is the economics `model.ids` joined with `+` (or `unknown` when absent);
  `spec` is the economics `service_name` (default `unknown`).
- Unavailable and null values are omitted, never coerced to zero. `zero_marginal`
  cost is emitted as an explicit measurement only when accounting provides it.
- Cached and reasoning tokens are separate `token_kind` series, never added into
  `input`/`output` by the export. There is no `total_tokens` family.
- Per-stage cost and the `stage="all"` run total share `factory_run_cost_usd`;
  dashboards must filter `stage="all"` for totals. Without a pricing catalog, no
  cost series are emitted.
- Existing `factory_harness_*` metrics are unchanged and are not pushed in this
  stream.

### Export safety and cleanup

Export is opt-in via `FACTORY_PUSHGATEWAY_URL`; when unset or blank it is a no-op.
Failures only print a redacted warning (`metrics export failed: <code>`) to stderr
and never change run/approval status or exit codes; warning codes are
`pushgateway_url_invalid`, `economics_unavailable` and `pushgateway_error`, with no
URL, host or path included. The URL must be `http`/`https` without credentials,
query or fragment.

After a successful push, cleanup best-effort deletes Pushgateway groups for sibling
run directories whose `state.sqlite3` is older than 24 hours. It skips the current
run, recent runs, symlinks, dirs without a regular `state.sqlite3`, and invalid run
ids; cleanup errors are ignored. Pushgateway itself is memory-only: Prometheus keeps
7-day history and runners repush on each phase.

## Home-lab monitoring and dashboard

Desired-state changes live in the home-lab repository (committed/pushed only when
approved), not in this repo:

- `monitoring/24-pushgateway.yaml`: `prom/pushgateway:v1.11.1` Deployment and
  NodePort Service `pushgateway` in namespace `monitoring` (`9091 -> 30991`; in-cluster
  `pushgateway.monitoring.svc:9091`, VM push URL `http://<k8s-node>:30991`). Memory
  only, no auth (lab-internal).
- `monitoring/kube-prometheus-stack-values.yaml` (`additionalScrapeConfigs`):
  - job `prometheus-pushgateway` scrapes `pushgateway.monitoring.svc:9091` with
    `honor_labels: true` so pushed `job="factory-run"` and run labels survive;
  - jobs `factory-vm-cadvisor` and `factory-vm-node` scrape the discovered DHCP
    address `<vm-ip>:8080` and `<vm-ip>:9100` with instance label `factory-docker`.
- VM exporters run as containers from `deploy/docker-vm/monitoring.compose.yaml`,
  started/updated by wrapper `deploy`: cAdvisor
  `gcr.io/cadvisor/cadvisor:v0.52.1` on `:8080` (privileged, read-only host mounts)
  and node-exporter `prom/node-exporter:v1.8.2` on `:9100` (`pid: host`,
  `--path.rootfs=/host`).
- Dashboard ConfigMap `dashboard-service-factory` in
  `monitoring/25-dashboard-service-factory.yaml` (`grafana_dashboard: "1"`, folder
  `service-factory`, UID `service-factory`, last 24 hours) is generated by
  `monitoring/dashboards/gen-service-factory-dashboard.py`. Edit the generator, not
  the generated YAML. Variables: `model`, `run_id`, `spec` from `factory_run_info`,
  plus `node_instance` and `cadvisor_instance` scoped to the `factory-vm-*` jobs.
  Panels cover run overview, model comparison, stage breakdown, gates, cost (empty
  until pricing is configured and cost is available), VM CPU/memory/filesystem/
  network/disk from node-exporter, and `sf-*` container CPU/memory/network from
  cAdvisor.
- `argocd/apps/monitoring.yaml` include list, `monitoring/install.sh` and the
  home-lab `README.md` include the new Pushgateway and dashboard.

### Sync and rollback

After pushing the home-lab changes to the `develop` branch, sync the manual apps
with dry-run first, inspect the diff, then confirm (no prune):

```bash
scripts/home-lab k8s sync monitoring --dry-run
scripts/home-lab k8s sync monitoring --confirm
scripts/home-lab k8s sync kps --dry-run
scripts/home-lab k8s sync kps --confirm
```

If the Argo app specs under `argocd/apps/` changed, also check/sync the `lab-apps`
app (it manages `argocd/apps/*.yaml`). `monitoring/install.sh` remains the path for
a full Helm apply of `kube-prometheus-stack-values.yaml`; never read `secrets/` or
`secrets.local.md`.

Verify Prometheus targets `prometheus-pushgateway`, `factory-vm-cadvisor` and
`factory-vm-node` are up, run a scripted `LocalTarget` run (manual `docker run` with
scripted env, see below) with `FACTORY_PUSHGATEWAY_URL` set, and query
`factory_run_info`, `factory_run_tokens`, `factory_run_gate_status`,
`container_cpu_usage_seconds_total` and `node_*` series. The Grafana sidecar should
load the dashboard ConfigMap.

To revert: revert the home-lab commit(s), push, and sync `monitoring`/`kps` again
with dry-run/confirm. No prune is used and no shared resources are deleted.

## Operational checks

Automated checks in this repository do not make paid model calls:

```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check packages
uv run lint-imports
make check            # includes non-docker pytest suite and ratchet structure check
make ratchet          # runs regression tests referenced by the lesson ledger
make scan-published   # scans published evidence tree
```

Targeted tests for this feature:

```bash
uv run pytest -q packages/harness/tests/test_run_metrics_export.py \
  packages/factory/tests/test_metrics_export.py \
  packages/factory/tests/test_vm_runner.py
```

End-to-end verification on the VM uses only scripted mode (no paid calls): deploy
the runner image, then invoke the runner container with a manual `docker run` using
scripted-mode env and fixtures (the wrapper's `run` hardcodes live mode and requires
`/etc/factory/secrets.env`, so it is not used for scripted checks). Confirm G1–G9
pass, artifacts persist under `/srv/factory/runs`, and (with
`FACTORY_PUSHGATEWAY_URL` set) `factory_run_info`, token and gate series and `sf-*`
cAdvisor series appear in Prometheus. Live runs are launched only by the owner after
creating `/etc/factory/secrets.env`, for example three concurrent models of one spec
via repeated `--model` arguments.

To check a live VM without paid calls, use read-only SSH (`docker ps`, `docker logs
sf-resume-<run_id>`, `curl` against `:8080`/`:9100` and Pushgateway `/-/metrics`).

## Limitations

- The Docker VM path releases only with `LocalTarget`; `KubernetesTarget`, Argo
  releases and per-run namespace/topic/GitOps isolation are out of scope.
- Only the live single-provider `opencode` contract with an explicit model id is
  supported by the wrapper; routed multi-provider configurations are not.
- Cost metrics and dashboard cost panels require an owner-supplied non-secret
  `/srv/factory/config/pricing.json`; otherwise cost is unavailable and omitted.
- The wrapper never creates or manages secrets. Live runs require the owner to
  create `/etc/factory/secrets.env` with mode `0600` on the VM.
- No logs are shipped to Loki; use `factory_vm.py logs <run_id> [-f]` or SSH
  `docker logs` on the VM. Only the resume container remains for `logs`; phase-1
  containers are removed on exit.
- The VM uses DHCP. Prometheus static scrape targets in the home-lab values file use
  the currently discovered `<vm-ip>`; if the address changes, update the values file
  and re-sync/re-apply. The dashboard uses instance selectors, not IP literals.
- Run artifacts, workspaces and state stay under `/srv/factory/runs` until the owner
  removes them; the wrapper does not delete runs. Pushgateway groups older than 24
  hours are cleaned up best-effort only after a successful push.
- Pushgateway is memory-only and unauthenticated (lab-internal); Prometheus retains
  7 days of metric history.
- The VM was created as a home-lab mutation; home-lab tooling offers no VM delete,
  and shared lab resources are never destroyed by these workflows.
