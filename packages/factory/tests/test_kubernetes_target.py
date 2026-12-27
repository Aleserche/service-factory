from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from build_helpers import (
    PINGPONG_DIR,
    REPO_ROOT,
    approve,
    clean_factory_env,
    connect,
    resume,
    rows,
    start_paused_run,
)
from confluent_kafka import Producer
from factory_harness.digests import sha256_bytes
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.redaction import Redactor, scan_sensitive_text
from jsonschema import Draft202012Validator
from service_factory.config import FactoryConfig, load_config, make_config_redactor
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.pipeline import resume as resume_module
from service_factory.pipeline.release import make_release_target, run_release_stage
from service_factory.planner.models import Plan
from service_factory.release import (
    BuildImageResult,
    DeployResult,
    ReleaseTarget,
    ReleaseTargetUnavailable,
)
from service_factory.release.argo import ArgoCdApiClient
from service_factory.release.checks import free_port
from service_factory.release.kubectl import (
    CliPortForwardHandle,
    KubectlCliClient,
    KubectlClientError,
)
from service_factory.release.kubernetes import KubernetesTarget, source_content_hash
from service_factory.release.parity import (
    chart_parity_drift,
    generated_manifest_drift,
    resolve_shared_chart_dir,
    shared_chart_drift,
)
from service_factory.release.process import run_command
from service_factory.render import render_workspace
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import NormalizedSpec

REPO_TEST_ROOT = REPO_ROOT
GITOPS_TOKEN = "gitops-secret-token-value-12345"
ARGOCD_TOKEN = "argocd-secret-token-value-67890"
REGISTRY = "registry.factory.test/team"
BUILDKIT_ADDR = "tcp://buildkit.factory.test:1234"
KAFKA_SECRET_PASSWORD = "kafka-secret-password-value"
BUILD_DIGEST = "sha256:" + "b" * 64


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def _spec(folder: Path = PINGPONG_DIR) -> NormalizedSpec:
    manifest = load_template_manifest()
    validated = run_deterministic_validation(folder, manifest)
    assert validated.spec is not None
    return NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))


def _render_workspace(
    spec_folder: Path, run_root: Path, planner_fixture: Path
) -> tuple[Path, NormalizedSpec]:
    manifest = load_template_manifest()
    validated = run_deterministic_validation(spec_folder, manifest)
    assert validated.spec is not None
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    plan_payload = json.loads(planner_fixture.read_text(encoding="utf-8"))["structured"]["plan"]
    plan = Plan.model_validate(plan_payload).model_copy(update={"spec_digest": spec.spec_digest})
    rendered = render_workspace(
        spec=spec,
        plan=plan,
        manifest=manifest,
        run_dir=run_root,
        redactor=Redactor(),
    )
    return rendered.workspace_root, spec


def _run_git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _init_gitops_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "gitops-remote.git"
    work = tmp_path / "gitops-work"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(work)], check=True, capture_output=True)
    _run_git(work, "config", "user.email", "test@example.invalid")
    _run_git(work, "config", "user.name", "Test")
    (work / "README.md").write_text("# GitOps\n", encoding="utf-8")
    _run_git(work, "add", "README.md")
    _run_git(work, "commit", "-m", "init")
    _run_git(work, "remote", "add", "origin", str(remote))
    _run_git(work, "push", "-u", "origin", "main")
    return work, remote


def _make_buildctl_stub(tmp_path: Path) -> tuple[Path, Path]:
    script = tmp_path / "buildctl-stub.py"
    log_path = tmp_path / "buildctl-calls.jsonl"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        f"log = pathlib.Path({str(log_path)!r})\n"
        "meta = None\n"
        "for i, item in enumerate(args):\n"
        "    if item == '--metadata-file':\n"
        "        meta = args[i + 1]\n"
        "if meta:\n"
        "    pathlib.Path(meta).write_text(json.dumps({'containerimage.digest': "
        f"{BUILD_DIGEST!r}" + "}))\n"
        "log.write_text(log.read_text() + json.dumps({'argv': args, "
        "'has_factory_env': any(k.startswith('FACTORY_') for k in os.environ)}) + '\\n' "
        "if log.exists() else json.dumps({'argv': args, "
        "'has_factory_env': any(k.startswith('FACTORY_') for k in os.environ)}) + '\\n')\n"
        "outputs = [item for item in args if item.startswith('type=image')]\n"
        "print('pushing ' + (outputs[0] if outputs else 'image'))\n"
        "print('built " + BUILD_DIGEST + "')\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script, log_path


@contextmanager
def _argo_stub(
    *,
    revision_fn: Callable[[], str],
    sync_status: str = "Synced",
    health_status: str = "Healthy",
    expected_token: str = ARGOCD_TOKEN,
    revisions_fn: Callable[[], list[str]] | None = None,
    include_revision: bool = True,
):
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            requests.append(
                {
                    "method": "GET",
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                }
            )
            if self.headers.get("Authorization") != f"Bearer {expected_token}":
                self.send_response(401)
                self.end_headers()
                return
            sync_payload: dict[str, Any] = {"status": sync_status}
            if revisions_fn is not None:
                sync_payload["revisions"] = revisions_fn()
            if include_revision:
                sync_payload["revision"] = revision_fn()
            body = json.dumps(
                {
                    "metadata": {"name": "pingpong-test"},
                    "status": {
                        "sync": sync_payload,
                        "health": {"status": health_status},
                    },
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            requests.append({"method": "POST", "path": self.path})
            self.send_response(405)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = server.server_address
        yield f"http://{address[0]}:{address[1]}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def _pingpong_app_server(bootstrap: str):
    producer = Producer({"bootstrap.servers": bootstrap})
    state: dict[str, Any] = {"posted": 0, "produced": 0, "messages": []}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: dict[str, Any]) -> None:
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health/ready":
                self._send(200, {"status": "ok", "checks": {"kafka": True}})
                return
            if self.path == "/metrics":
                posted = state["posted"]
                produced = state["produced"]
                labels = 'service="pingpong",route="/ping",method="POST"'
                lines = [
                    "# TYPE http_requests_total counter",
                    f'http_requests_total{{{labels},status="202"}} {posted}',
                    "# TYPE http_request_duration_seconds histogram",
                    f'http_request_duration_seconds_bucket{{{labels},le="+Inf"}} {posted}',
                    f"http_request_duration_seconds_count{{{labels}}} {posted}",
                    f"http_request_duration_seconds_sum{{{labels}}} 0.01",
                    "# TYPE events_produced_total counter",
                    'events_produced_total{service="pingpong",'
                    f'topic="pingpong.pongs.v1",event="pong"}} {produced}',
                    "",
                ]
                payload = "\n".join(lines).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self._send(404, {"detail": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/ping":
                self._send(404, {"detail": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            message = str(body.get("message", ""))
            ping_id = str(uuid.uuid4())
            envelope = {
                "event_id": str(uuid.uuid4()),
                "event_type": "pong",
                "schema_version": 1,
                "source": "pingpong",
                "occurred_at": "2026-12-26T00:00:00Z",
                "data": {
                    "ping_id": ping_id,
                    "message": message,
                    "ponged_at": "2026-12-26T00:00:00Z",
                },
            }
            producer.produce(
                "pingpong.pongs.v1",
                key=ping_id.encode(),
                value=json.dumps(envelope).encode(),
            )
            producer.flush(10.0)
            state["posted"] += 1
            state["produced"] += 1
            state["messages"].append(message)
            self._send(202, {"ping_id": ping_id, "status": "accepted"})

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = server.server_address
        port = int(address[1])
        yield f"http://{address[0]}:{port}", state, port
    finally:
        producer.flush(5.0)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class _FakeHandle:
    def __init__(self, local_port: int, closed: list[bool]) -> None:
        self.local_port = local_port
        self._closed = closed

    def close(self) -> None:
        self._closed.append(True)


class _FakeKubectlClient:
    def __init__(
        self,
        *,
        port: int,
        digest: str,
        workspace_holder: dict[str, Any],
        ready_replicas: int = 1,
        running_digests: list[str] | None = None,
    ) -> None:
        self.port = port
        self.digest = digest
        self.workspace_holder = workspace_holder
        self.ready_replicas = ready_replicas
        self.running_digests = running_digests
        self.port_forward_calls: list[dict[str, Any]] = []
        self.closed: list[bool] = []

    def read_deployment_state(
        self, *, namespace: str, service: str, timeout_s: float
    ) -> dict[str, Any]:
        del namespace, service, timeout_s
        return {
            "ready_replicas": self.ready_replicas,
            "running_image_digests": (
                self.running_digests if self.running_digests is not None else [self.digest]
            ),
        }

    def read_configmap(
        self, *, namespace: str, name: str, timeout_s: float
    ) -> dict[str, Any] | None:
        del timeout_s
        workspace = Path(self.workspace_holder["workspace"])
        dashboard = json.loads(
            (workspace / "dashboards" / f"{self.workspace_holder['service']}.json").read_text(
                encoding="utf-8"
            )
        )
        return {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": name,
                "namespace": namespace,
                "labels": {"grafana_dashboard": "1"},
            },
            "data": {f"{self.workspace_holder['service']}-dashboard.json": json.dumps(dashboard)},
        }

    def open_port_forward(
        self, *, namespace: str, service: str, local_port: int, timeout_s: float
    ) -> _FakeHandle:
        self.port_forward_calls.append(
            {
                "namespace": namespace,
                "service": service,
                "local_port": local_port,
                "timeout_s": timeout_s,
            }
        )
        return _FakeHandle(self.port, self.closed)


def _lab_config(
    *,
    tmp_path: Path,
    gitops_repo: Path,
    argocd_url: str,
    buildctl_bin: Path,
    kafka_bootstrap: str,
    kubeconfig: Path,
    wait_ready_timeout_s: float = 300.0,
) -> FactoryConfig:
    kubeconfig.write_text("apiVersion: v1\n", encoding="utf-8")
    return FactoryConfig(
        target_kind="kubernetes",
        registry=REGISTRY,
        buildkit_addr=BUILDKIT_ADDR,
        buildctl_bin=str(buildctl_bin),
        gitops_repo=gitops_repo,
        gitops_branch="main",
        gitops_remote="origin",
        gitops_token=GITOPS_TOKEN,
        gitops_user="oauth2",
        argocd_url=argocd_url,
        argocd_token=ARGOCD_TOKEN,
        argocd_app="pingpong-test",
        argocd_verify_tls=False,
        wait_ready_timeout_s=wait_ready_timeout_s,
        kubeconfig=kubeconfig,
        kafka_bootstrap_servers=kafka_bootstrap,
        kafka_sasl_username="lab-user",
        kafka_sasl_password=KAFKA_SECRET_PASSWORD,
    )


def test_generated_service_manifests_match_lab_shared_chart_parity_contract(
    tmp_path: Path,
) -> None:
    for service_name, planner in (
        ("pingpong", REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json"),
        (
            "echo-chain",
            REPO_ROOT / "fixtures" / "scripted" / "echo-chain" / "planner" / "1.json",
        ),
    ):
        spec_folder = REPO_ROOT / "specs" / service_name
        workspace, _spec_value = _render_workspace(spec_folder, tmp_path / service_name, planner)
        assert generated_manifest_drift(workspace, service_name) == []
    assert shared_chart_drift() == []
    workspace, _spec_value = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "parity",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    chart_dir = resolve_shared_chart_dir()
    assert chart_parity_drift(workspace, "pingpong", chart_dir) == []


def test_parity_contract_fails_on_generated_manifest_or_shared_chart_drift(
    tmp_path: Path,
) -> None:
    workspace, _spec_value = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "generated-drift",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    deployment_path = workspace / "deploy" / "k8s" / "deployment.yaml"
    deployment = yaml.safe_load(deployment_path.read_text(encoding="utf-8"))
    deployment["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]["path"] = (
        "/wrong"
    )
    deployment_path.write_text(yaml.safe_dump(deployment), encoding="utf-8")
    drift = generated_manifest_drift(workspace, "pingpong")
    assert any("readiness probe path" in item for item in drift)

    chart_mutations = [
        (
            "deployment.yaml",
            "prometheus.io/scrape",
            "prometheus.io/disabled",
            "scrape annotation",
        ),
        ("deployment.yaml", "/health/ready", "/health/ready-v2", "readiness probe path"),
        ("deployment.yaml", "runAsUser: 10001", "runAsUser: 0", "uid 10001"),
        ("deployment.yaml", "  replicas: 1\n", "  replicas: 2\n", "deployment replicas=1"),
        (
            "deployment.yaml",
            "port: 8000\n            initialDelaySeconds: 5",
            "port: 8001\n            initialDelaySeconds: 5",
            "readiness probe port",
        ),
        ("service.yaml", "port: 80", "port: 8080", "service port 80 -> 8000"),
        (
            "dashboard-configmap.yaml",
            "{{ .Values.serviceName }}-dashboard.json",
            "dashboard.json",
            "dashboard data key",
        ),
    ]
    source_chart_dir = resolve_shared_chart_dir()
    for index, (filename, old, new, expected) in enumerate(chart_mutations):
        chart_copy = tmp_path / f"shared-chart-{index}"
        shutil.copytree(source_chart_dir, chart_copy)
        target = chart_copy / "templates" / filename
        chart_text = target.read_text(encoding="utf-8")
        assert old in chart_text, (filename, old)
        target.write_text(chart_text.replace(old, new, 1), encoding="utf-8")
        drift = shared_chart_drift(chart_copy)
        assert any(expected in item for item in drift), (expected, drift)


def test_lab_config_env_parsing_and_secret_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kubeconfig = tmp_path / "kubeconfig"
    monkeypatch.setenv("FACTORY_CONFIG", str(REPO_ROOT / "config" / "factory.toml"))
    monkeypatch.setenv("FACTORY_TARGET", "kubernetes")
    monkeypatch.setenv("FACTORY_GITOPS_REPO", str(tmp_path / "clone"))
    monkeypatch.setenv("FACTORY_GITOPS_BRANCH", "develop")
    monkeypatch.setenv("FACTORY_GITOPS_REMOTE", "lab")
    monkeypatch.setenv("FACTORY_GITOPS_TOKEN", GITOPS_TOKEN)
    monkeypatch.setenv("FACTORY_GITOPS_USER", "gitlab-ci-token")
    monkeypatch.setenv("FACTORY_REGISTRY", REGISTRY)
    monkeypatch.setenv("FACTORY_BUILDKIT_ADDR", BUILDKIT_ADDR)
    monkeypatch.setenv("FACTORY_BUILDCTL_BIN", "/opt/buildctl")
    monkeypatch.setenv("FACTORY_KUBECTL_BIN", "/opt/kubectl")
    monkeypatch.setenv("FACTORY_KUBECONFIG", str(kubeconfig))
    monkeypatch.setenv("FACTORY_ARGOCD_URL", "https://argo.factory.test")
    monkeypatch.setenv("FACTORY_ARGOCD_TOKEN", ARGOCD_TOKEN)
    monkeypatch.setenv("FACTORY_ARGOCD_APP", "pingpong-test")
    monkeypatch.setenv("FACTORY_ARGOCD_VERIFY_TLS", "false")
    monkeypatch.setenv("FACTORY_WAIT_READY_TIMEOUT_S", "180")
    monkeypatch.setenv("FACTORY_SHARED_CHART_DIR", str(tmp_path / "chart"))
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker.factory.test:9093")
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "SASL_SSL")
    monkeypatch.setenv("KAFKA_SASL_MECHANISM", "SCRAM-SHA-512")
    monkeypatch.setenv("KAFKA_SASL_USERNAME", "factory-user")
    monkeypatch.setenv("KAFKA_SASL_PASSWORD", KAFKA_SECRET_PASSWORD)
    config = load_config()
    assert config.target_kind == "kubernetes"
    assert config.gitops_repo == tmp_path / "clone"
    assert config.gitops_branch == "develop"
    assert config.gitops_remote == "lab"
    assert config.gitops_token == GITOPS_TOKEN
    assert config.gitops_user == "gitlab-ci-token"
    assert config.registry == REGISTRY
    assert config.buildkit_addr == BUILDKIT_ADDR
    assert config.buildctl_bin == "/opt/buildctl"
    assert config.kubectl_bin == "/opt/kubectl"
    assert config.kubeconfig == kubeconfig
    assert config.argocd_url == "https://argo.factory.test"
    assert config.argocd_token == ARGOCD_TOKEN
    assert config.argocd_app == "pingpong-test"
    assert config.argocd_verify_tls is False
    assert config.wait_ready_timeout_s == 180.0
    assert config.kafka_bootstrap_servers == "broker.factory.test:9093"
    assert config.kafka_security_protocol == "SASL_SSL"
    assert config.kafka_sasl_mechanism == "SCRAM-SHA-512"
    assert config.kafka_sasl_username == "factory-user"
    assert config.kafka_sasl_password == KAFKA_SECRET_PASSWORD
    secrets = set(config.secret_values())
    assert {GITOPS_TOKEN, ARGOCD_TOKEN, KAFKA_SECRET_PASSWORD, REGISTRY, BUILDKIT_ADDR} <= secrets
    monkeypatch.setenv("FACTORY_ARGOCD_VERIFY_TLS", "not-a-boolean")
    with pytest.raises(ValueError, match="FACTORY_ARGOCD_VERIFY_TLS"):
        load_config()
    monkeypatch.setenv("FACTORY_ARGOCD_VERIFY_TLS", "false")
    monkeypatch.setenv("FACTORY_WAIT_READY_TIMEOUT_S", "0")
    with pytest.raises(ValueError, match="FACTORY_WAIT_READY_TIMEOUT_S"):
        load_config()


def test_kubernetes_target_missing_lab_config_raises_named_unavailable(
    tmp_path: Path,
) -> None:
    with pytest.raises(ReleaseTargetUnavailable) as exc:
        make_release_target(
            config=FactoryConfig(target_kind="kubernetes"),
            workspace=tmp_path,
            run_dir=tmp_path,
            run_id="run-1",
            spec=_spec(),
            limits=LimitTracker(RunLimits()),
            redactor=Redactor(),
        )
    assert exc.value.error_code == "target_unavailable"
    assert "FACTORY_REGISTRY" in str(exc.value)


@pytest.mark.docker
def test_kubernetes_target_full_release_stage_builds_gitops_pushes_and_runs_checks(
    kafka_bootstrap: str,
    tmp_path: Path,
) -> None:
    workspace, spec = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "run",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    run_dir = tmp_path / "run"
    work, _remote = _init_gitops_repo(tmp_path)
    buildctl_bin, buildctl_log = _make_buildctl_stub(tmp_path)
    workspace_holder = {"workspace": workspace, "service": "pingpong"}

    def revision_fn() -> str:
        return _run_git(work, "rev-parse", "HEAD").stdout.strip()

    with (
        _pingpong_app_server(kafka_bootstrap) as (_url, _state, app_port),
        _argo_stub(revision_fn=revision_fn) as (argo_url, argo_requests),
    ):
        config = _lab_config(
            tmp_path=tmp_path,
            gitops_repo=work,
            argocd_url=argo_url,
            buildctl_bin=buildctl_bin,
            kafka_bootstrap=kafka_bootstrap,
            kubeconfig=tmp_path / "kubeconfig",
        )
        redactor = Redactor(secret_values=list(config.secret_values()))
        fake_kubectl = _FakeKubectlClient(
            port=app_port,
            digest=BUILD_DIGEST,
            workspace_holder=workspace_holder,
        )
        target = KubernetesTarget(
            config=config,
            workspace=workspace,
            run_dir=run_dir,
            run_id="20261226T000000Z-pingpong-test01",
            spec=spec,
            limits=LimitTracker(RunLimits(smoke_timeout_s=5)),
            redactor=redactor,
            kubectl_client=fake_kubectl,
        )
        assert isinstance(target, ReleaseTarget)
        result = run_release_stage(
            workspace=workspace,
            run_dir=run_dir,
            run_id="20261226T000000Z-pingpong-test01",
            spec=spec,
            target=target,
            redactor=redactor,
            limits=LimitTracker(RunLimits(smoke_timeout_s=5)),
        )
        assert result.evidence.status == "pass"
        assert result.evidence.target_kind == "kubernetes"
        assert {gate.gate_id: gate.status for gate in result.gates} == {
            "G6": "pass",
            "G7": "pass",
            "G8": "pass",
            "G9": "pass",
        }
        for gate in result.gates:
            for artifact in gate.artifacts:
                path = run_dir / artifact.path
                assert path.is_file()
                assert artifact.sha256 == sha256_bytes(path.read_bytes())
        assert len(fake_kubectl.port_forward_calls) == 1
        assert fake_kubectl.port_forward_calls[0]["service"] == "pingpong"
        assert fake_kubectl.port_forward_calls[0]["namespace"] == "pingpong-test"
        cleanup_errors = target.cleanup()
        assert cleanup_errors == []
        assert fake_kubectl.closed == [True]
        assert argo_requests
        assert all(item["method"] == "GET" for item in argo_requests)
        assert all(item["path"] == "/api/v1/applications/pingpong-test" for item in argo_requests)
        assert all(item.get("authorization") == f"Bearer {ARGOCD_TOKEN}" for item in argo_requests)

    release_commit = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    changed_files = _run_git(
        work, "show", "--pretty=format:", "--name-only", "HEAD"
    ).stdout.splitlines()
    assert changed_files == ["apps/factory/pingpong-test/values.yaml"]
    values_text = (work / "apps" / "factory" / "pingpong-test" / "values.yaml").read_text(
        encoding="utf-8"
    )
    values = yaml.safe_load(values_text)
    assert values_text.lstrip().startswith("{")
    assert json.loads(values_text) == values
    assert set(values) == {"serviceName", "image", "config", "dashboard"}
    assert values["serviceName"] == "pingpong"
    assert set(values["image"]) == {"tag", "digest"}
    assert values["image"]["tag"] == f"sha-{source_content_hash(workspace)}"
    assert values["image"]["digest"] == BUILD_DIGEST
    assert values["config"] == {
        "PINGPONG_API_HOST": "0.0.0.0",
        "PINGPONG_API_PORT": "8000",
        "PINGPONG_LOG_LEVEL": "INFO",
    }
    local_dashboard = json.loads(
        (workspace / "dashboards" / "pingpong.json").read_text(encoding="utf-8")
    )
    assert values["dashboard"] == local_dashboard
    assert scan_sensitive_text(values_text) == []
    values_schema = json.loads(
        (REPO_ROOT / "contracts" / "release-values.schema.json").read_text(encoding="utf-8")
    )
    assert not list(Draft202012Validator(values_schema).iter_errors(values))
    assert release_commit in _run_git(work, "ls-remote", "origin", "refs/heads/main").stdout
    remote_values = _run_git(
        work.parent / "gitops-remote.git",
        "show",
        "main:apps/factory/pingpong-test/values.yaml",
    ).stdout
    assert remote_values == values_text

    build_calls = [
        json.loads(line)
        for line in buildctl_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(build_calls) == 1
    assert build_calls[0]["has_factory_env"] is False
    argv = build_calls[0]["argv"]
    build_argv = " ".join(argv)
    assert GITOPS_TOKEN not in build_argv
    assert ARGOCD_TOKEN not in build_argv
    assert KAFKA_SECRET_PASSWORD not in build_argv
    assert argv[:2] == ["--addr", BUILDKIT_ADDR]
    assert "build" in argv
    assert "--local" in argv
    assert f"context={workspace}" in argv
    assert f"dockerfile={workspace}" in argv
    expected_tag = f"sha-{source_content_hash(workspace)}"
    image_output = next(item for item in argv if item.startswith("type=image"))
    assert image_output == f"type=image,name={REGISTRY}/pingpong:{expected_tag},push=true"
    assert "--metadata-file" in argv
    assert "--frontend" in argv
    assert argv[argv.index("--frontend") + 1] == "dockerfile.v0"
    assert "dockerfile.v1" not in argv
    build_log = (run_dir / "evidence" / "attempt-0" / "G6-container_build.log").read_text(
        encoding="utf-8"
    )
    assert "dockerfile.v0" in build_log
    assert "dockerfile.v1" not in build_log

    forbidden_values = (
        GITOPS_TOKEN,
        ARGOCD_TOKEN,
        KAFKA_SECRET_PASSWORD,
        REGISTRY,
        BUILDKIT_ADDR,
        argo_url,
    )
    for relative in (
        "evidence/attempt-0/G6-container_build.log",
        "evidence/attempt-0/G7-deploy.log",
        "evidence/attempt-0/G7-ready.log",
        "evidence/attempt-0/G8-smoke.log",
        "evidence/attempt-0/G9-observability.log",
    ):
        text = (run_dir / relative).read_text(encoding="utf-8")
        for forbidden in forbidden_values:
            assert forbidden not in text, (relative, forbidden)
        assert scan_sensitive_text(text) == [], relative


def test_kubernetes_target_wait_ready_accepts_argo_multi_source_revisions(
    tmp_path: Path,
) -> None:
    workspace, spec = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "run",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    work, _remote = _init_gitops_repo(tmp_path)
    buildctl_bin, _build_log = _make_buildctl_stub(tmp_path)
    commit = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    build = BuildImageResult(ok=True, image_digest=BUILD_DIGEST, image_tag="sha-test")
    deploy = DeployResult(
        ok=True,
        target_kind="kubernetes",
        facts={"release_commit": commit, "deploy_ok": True},
    )

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    health_server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    health_thread = threading.Thread(target=health_server.serve_forever, daemon=True)
    health_thread.start()
    health_port = int(health_server.server_address[1])
    try:
        with _argo_stub(
            revision_fn=lambda: commit,
            revisions_fn=lambda: ["0.1.0", commit],
            include_revision=False,
        ) as (argo_url, _requests):
            config = _lab_config(
                tmp_path=tmp_path,
                gitops_repo=work,
                argocd_url=argo_url,
                buildctl_bin=buildctl_bin,
                kafka_bootstrap="127.0.0.1:1",
                kubeconfig=tmp_path / "kubeconfig",
                wait_ready_timeout_s=2.0,
            )
            fake_kubectl = _FakeKubectlClient(
                port=health_port,
                digest=BUILD_DIGEST,
                workspace_holder={"workspace": workspace, "service": "pingpong"},
            )
            target = KubernetesTarget(
                config=config,
                workspace=workspace,
                run_dir=tmp_path / "run-revisions",
                run_id="run-1",
                spec=spec,
                limits=LimitTracker(RunLimits(smoke_timeout_s=2.0)),
                redactor=Redactor(secret_values=list(config.secret_values())),
                kubectl_client=fake_kubectl,
            )
            ready = target.wait_ready(build, deploy)
            assert ready.ok is True
            assert ready.facts["sync_revision_match"] is True
            assert ready.facts["sync_revision"] == commit
            target.cleanup()
    finally:
        health_server.shutdown()
        health_server.server_close()
        health_thread.join(timeout=5)


def test_kubernetes_target_wait_ready_rejects_mismatched_multi_source_revisions(
    tmp_path: Path,
) -> None:
    workspace, spec = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "run",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    work, _remote = _init_gitops_repo(tmp_path)
    buildctl_bin, _build_log = _make_buildctl_stub(tmp_path)
    commit = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    build = BuildImageResult(ok=True, image_digest=BUILD_DIGEST, image_tag="sha-test")
    deploy = DeployResult(
        ok=True,
        target_kind="kubernetes",
        facts={"release_commit": commit, "deploy_ok": True},
    )
    cases = [
        ("missing_commit", lambda: ["wrong"], False, "Synced"),
        ("list_authoritative", lambda: ["wrong"], True, "Synced"),
        ("out_of_sync", lambda: [commit], False, "OutOfSync"),
    ]
    for case_name, revisions_fn, include_revision, sync_status in cases:
        with _argo_stub(
            revision_fn=lambda: commit,
            revisions_fn=revisions_fn,
            include_revision=include_revision,
            sync_status=sync_status,
        ) as (argo_url, _requests):
            config = _lab_config(
                tmp_path=tmp_path,
                gitops_repo=work,
                argocd_url=argo_url,
                buildctl_bin=buildctl_bin,
                kafka_bootstrap="127.0.0.1:1",
                kubeconfig=tmp_path / "kubeconfig",
                wait_ready_timeout_s=0.3,
            )
            target = KubernetesTarget(
                config=config,
                workspace=workspace,
                run_dir=tmp_path / f"run-{case_name}",
                run_id="run-1",
                spec=spec,
                limits=LimitTracker(RunLimits(smoke_timeout_s=0.3)),
                redactor=Redactor(secret_values=list(config.secret_values())),
                kubectl_client=_FakeKubectlClient(
                    port=1,
                    digest=BUILD_DIGEST,
                    workspace_holder={"workspace": workspace, "service": "pingpong"},
                ),
            )
            ready = target.wait_ready(build, deploy)
            assert ready.ok is False, case_name
            assert ready.facts["sync_revision_match"] is False, case_name
            target.cleanup()


def test_kubernetes_target_wait_ready_rejects_revision_digest_replicas_and_health(
    tmp_path: Path,
) -> None:
    workspace, spec = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "run",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    work, _remote = _init_gitops_repo(tmp_path)
    buildctl_bin, _build_log = _make_buildctl_stub(tmp_path)
    kubeconfig = tmp_path / "kubeconfig"
    commit = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    build = BuildImageResult(ok=True, image_digest=BUILD_DIGEST, image_tag="sha-test")
    deploy = DeployResult(
        ok=True,
        target_kind="kubernetes",
        facts={"release_commit": commit, "deploy_ok": True},
    )
    cases = [
        ("revision", "wrong-revision", 1, [BUILD_DIGEST], "Synced", "Healthy"),
        ("digest", commit, 1, ["sha256:" + "c" * 64], "Synced", "Healthy"),
        ("replicas", commit, 0, [BUILD_DIGEST], "Synced", "Healthy"),
        ("health", commit, 1, [BUILD_DIGEST], "Synced", "Degraded"),
        ("sync", commit, 1, [BUILD_DIGEST], "OutOfSync", "Healthy"),
    ]
    for case_name, revision, replicas, digests, sync_status, health_status in cases:
        with _argo_stub(
            revision_fn=lambda value=revision: value,
            sync_status=sync_status,
            health_status=health_status,
        ) as (argo_url, _requests):
            config = _lab_config(
                tmp_path=tmp_path,
                gitops_repo=work,
                argocd_url=argo_url,
                buildctl_bin=buildctl_bin,
                kafka_bootstrap="127.0.0.1:1",
                kubeconfig=kubeconfig,
                wait_ready_timeout_s=0.3,
            )
            fake_kubectl = _FakeKubectlClient(
                port=1,
                digest=BUILD_DIGEST,
                workspace_holder={"workspace": workspace, "service": "pingpong"},
                ready_replicas=replicas,
                running_digests=digests,
            )
            target = KubernetesTarget(
                config=config,
                workspace=workspace,
                run_dir=tmp_path / f"run-{case_name}",
                run_id="run-1",
                spec=spec,
                limits=LimitTracker(RunLimits(smoke_timeout_s=0.3)),
                redactor=Redactor(secret_values=list(config.secret_values())),
                kubectl_client=fake_kubectl,
            )
            ready = target.wait_ready(build, deploy)
            assert ready.ok is False, case_name
            assert ready.facts["healthy"] is False, case_name
            if case_name == "revision":
                assert ready.facts["sync_revision_match"] is False
            if case_name == "digest":
                assert ready.facts["image_digest_match"] is False
            if case_name == "replicas":
                assert ready.facts["ready_replicas"] == 0
            target.cleanup()


def test_kubernetes_target_deploy_fails_closed_on_dirty_clone_sensitive_values_or_push_failure(
    tmp_path: Path,
) -> None:
    workspace, spec = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "run",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    work, _remote = _init_gitops_repo(tmp_path)
    buildctl_bin, _build_log = _make_buildctl_stub(tmp_path)
    config = _lab_config(
        tmp_path=tmp_path,
        gitops_repo=work,
        argocd_url="http://127.0.0.1:1",
        buildctl_bin=buildctl_bin,
        kafka_bootstrap="127.0.0.1:1",
        kubeconfig=tmp_path / "kubeconfig",
    )
    redactor = Redactor(secret_values=list(config.secret_values()))
    valid_tag = "sha-" + "a" * 64
    build = BuildImageResult(ok=True, image_digest=BUILD_DIGEST, image_tag=valid_tag)
    target = KubernetesTarget(
        config=config,
        workspace=workspace,
        run_dir=tmp_path / "dirty-run",
        run_id="run-1",
        spec=spec,
        limits=LimitTracker(RunLimits()),
        redactor=redactor,
        kubectl_client=_FakeKubectlClient(
            port=1,
            digest=BUILD_DIGEST,
            workspace_holder={"workspace": workspace, "service": "pingpong"},
        ),
    )
    (work / "dirty.txt").write_text("dirty\n", encoding="utf-8")
    dirty = target.deploy(build)
    assert dirty.ok is False
    assert "uncommitted changes" in dirty.facts["error"]
    assert not (work / "apps" / "factory" / "pingpong-test" / "values.yaml").exists()
    (work / "dirty.txt").unlink()

    configmap_path = workspace / "deploy" / "k8s" / "configmap.yaml"
    original_configmap = configmap_path.read_text(encoding="utf-8")
    configmap = yaml.safe_load(original_configmap)
    configmap["data"]["PINGPONG_API_TOKEN"] = "supersecrettokenvalue12345"
    configmap_path.write_text(yaml.safe_dump(configmap), encoding="utf-8")
    sensitive = target.deploy(build)
    assert sensitive.ok is False
    assert "sensitive" in sensitive.facts["error"]
    configmap_path.write_text(original_configmap, encoding="utf-8")

    configmap = yaml.safe_load(original_configmap)
    configmap["data"]["PINGPONG_API_HOST"] = "10.20.30.40"
    configmap_path.write_text(yaml.safe_dump(configmap), encoding="utf-8")
    private = target.deploy(build)
    assert private.ok is False
    assert "sensitive" in private.facts["error"]
    configmap_path.write_text(original_configmap, encoding="utf-8")

    configmap = yaml.safe_load(original_configmap)
    configmap["data"]["PINGPONG_LOG_LEVEL"] = "line1\npassword=supersecretvalue"
    configmap_path.write_text(yaml.safe_dump(configmap), encoding="utf-8")
    multiline_secret = target.deploy(build)
    assert multiline_secret.ok is False
    assert "sensitive" in multiline_secret.facts["error"]
    configmap_path.write_text(original_configmap, encoding="utf-8")

    configmap = yaml.safe_load(original_configmap)
    configmap["data"]["PINGPONG_LOG_LEVEL"] = "line1\nfoo.internal"
    configmap_path.write_text(yaml.safe_dump(configmap), encoding="utf-8")
    multiline_private = target.deploy(build)
    assert multiline_private.ok is False
    assert "sensitive" in multiline_private.facts["error"]
    configmap_path.write_text(original_configmap, encoding="utf-8")

    malformed = target.deploy(
        BuildImageResult(ok=True, image_digest="not-a-digest", image_tag=valid_tag)
    )
    assert malformed.ok is False
    assert "release values rendering failed" in malformed.facts["error"]

    cleanup_before = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    original_status = _run_git(work, "status", "--porcelain").stdout
    assert original_status == ""
    _run_git(work, "remote", "set-url", "origin", str(tmp_path / "missing-remote.git"))
    push_fail = target.deploy(build)
    assert push_fail.ok is False
    assert "push failed" in push_fail.facts["error"]
    assert _run_git(work, "rev-parse", "HEAD").stdout.strip() == cleanup_before
    assert _run_git(work, "status", "--porcelain").stdout == ""
    assert not (work / "apps" / "factory" / "pingpong-test" / "values.yaml").exists()


def test_real_kubectl_cli_reads_only_get_and_redacts_environment(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "kubectl-calls.jsonl"
    stub = tmp_path / "kubectl-stub.py"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "has_factory = any(k.startswith('FACTORY_') or k == 'KAFKA_SASL_PASSWORD' "
        "for k in os.environ)\n"
        f"pathlib.Path({str(log_path)!r}).open('a').write("
        "json.dumps({'argv': args, 'has_factory_env': has_factory}) + '\\n')\n"
        "joined = ' '.join(args)\n"
        "sys.stderr.write('WARNING: kubeconfig is group-readable\\n')\n"
        "if 'get deployment' in joined:\n"
        "    print(json.dumps({'status': {'readyReplicas': 2}}))\n"
        "elif 'get pods' in joined:\n"
        "    pending = {'status': {'phase': 'Pending', 'containerStatuses': [{'image': '"
        "registry.test/app@sha256:"
        + "e"
        * 64
        + "', 'state': {'waiting': {'reason': 'ImagePullBackOff'}}}]}}\n"
        "    running = {'status': {'phase': 'Running', 'containerStatuses': [{'imageID': 'docker-pullable://registry.test/app@sha256:"
        + "d" * 64
        + "', 'image': 'registry.test/app:tag@sha256:"
        + "f" * 64
        + "', 'state': {'running': {'startedAt': 'now'}}}]}}\n"
        "    print(json.dumps({'items': [pending, running]}))\n"
        "elif 'get configmap' in joined:\n"
        "    print(json.dumps({'metadata': {'name': 'pingpong-dashboard'}, 'data': {}}))\n"
        "else:\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\n", encoding="utf-8")
    client = KubectlCliClient(kubeconfig=kubeconfig, kubectl_bin=str(stub), redactor=Redactor())
    state = client.read_deployment_state(namespace="pingpong-test", service="pingpong", timeout_s=5)
    assert state["ready_replicas"] == 2
    assert state["running_image_digests"] == ["sha256:" + "d" * 64]
    assert state["running_image_digests"] != ["sha256:" + "e" * 64]
    configmap = client.read_configmap(
        namespace="pingpong-test", name="pingpong-dashboard", timeout_s=5
    )
    assert configmap is not None
    calls = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(calls) == 3
    for call in calls:
        argv = call["argv"]
        assert call["has_factory_env"] is False
        assert "--kubeconfig" in argv
        assert str(kubeconfig) in argv
        assert "--namespace" in argv
        assert "pingpong-test" in argv
        assert "get" in argv
        assert not any(
            token in argv
            for token in ("apply", "delete", "patch", "scale", "edit", "create", "replace")
        )
        assert "secret" not in [item.lower() for item in argv]
        assert "application" not in [item.lower() for item in argv]


def test_argo_client_is_read_only_get_with_bearer_token() -> None:
    with _argo_stub(revision_fn=lambda: "abc1234") as (argo_url, requests):
        client = ArgoCdApiClient(base_url=argo_url, token=ARGOCD_TOKEN, verify_tls=False)
        try:
            document = client.get_application("pingpong-test")
        finally:
            client.close()
    assert document["status"]["sync"]["revision"] == "abc1234"
    assert len(requests) == 1
    assert requests[0]["method"] == "GET"
    assert requests[0]["path"] == "/api/v1/applications/pingpong-test"
    assert requests[0]["authorization"] == f"Bearer {ARGOCD_TOKEN}"


def test_kubectl_cli_rejects_non_read_only_commands_and_git_auth_stays_in_env(
    tmp_path: Path,
) -> None:
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\n", encoding="utf-8")
    client = KubectlCliClient(kubeconfig=kubeconfig, kubectl_bin="/bin/true")
    with pytest.raises(Exception, match="not read-only"):
        client._read_only_result(
            namespace="pingpong-test",
            args=["apply", "-f", "x.yaml"],
            timeout_s=1.0,
            display="kubectl apply",
        )
    with pytest.raises(Exception, match="not read-only"):
        client._read_only_result(
            namespace="pingpong-test",
            args=["delete", "secret", "kafka-connection"],
            timeout_s=1.0,
            display="kubectl delete",
        )

    work, _remote = _init_gitops_repo(tmp_path)
    buildctl_bin, _build_log = _make_buildctl_stub(tmp_path)
    config = _lab_config(
        tmp_path=tmp_path,
        gitops_repo=work,
        argocd_url="http://127.0.0.1:1",
        buildctl_bin=buildctl_bin,
        kafka_bootstrap="127.0.0.1:1",
        kubeconfig=kubeconfig,
    )
    target = KubernetesTarget(
        config=config,
        workspace=tmp_path / "workspace",
        run_dir=tmp_path / "run",
        run_id="run-1",
        spec=_spec(),
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(secret_values=list(config.secret_values())),
        kubectl_client=_FakeKubectlClient(
            port=1,
            digest=BUILD_DIGEST,
            workspace_holder={"workspace": tmp_path / "workspace", "service": "pingpong"},
        ),
    )
    git_env = target._git_env()
    assert git_env["GIT_TERMINAL_PROMPT"] == "0"
    assert git_env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert git_env["GIT_CONFIG_SYSTEM"] == os.devnull
    assert git_env["GIT_CONFIG_KEY_0"] == "http.extraheader"
    assert GITOPS_TOKEN not in git_env["GIT_CONFIG_VALUE_0"]
    assert git_env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")
    decoded = base64.b64decode(git_env["GIT_CONFIG_VALUE_0"].split(" ", 2)[2]).decode()
    assert decoded == f"oauth2:{GITOPS_TOKEN}"
    assert not any(key.startswith("FACTORY_") for key in git_env)
    assert not any(key.startswith("KAFKA_") for key in git_env)
    target.cleanup()


def test_make_release_target_builds_kubernetes_target_from_configured_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FACTORY_CONFIG", str(REPO_ROOT / "config" / "factory.toml"))
    monkeypatch.setenv("FACTORY_TARGET", "kubernetes")
    monkeypatch.setenv("FACTORY_GITOPS_REPO", str(tmp_path / "clone"))
    monkeypatch.setenv("FACTORY_GITOPS_BRANCH", "main")
    monkeypatch.setenv("FACTORY_REGISTRY", REGISTRY)
    monkeypatch.setenv("FACTORY_BUILDKIT_ADDR", BUILDKIT_ADDR)
    monkeypatch.setenv("FACTORY_ARGOCD_URL", "https://argo.factory.test")
    monkeypatch.setenv("FACTORY_KUBECONFIG", str(tmp_path / "kubeconfig"))
    config = load_config()
    target = make_release_target(
        config=config,
        workspace=tmp_path,
        run_dir=tmp_path / "run",
        run_id="run-1",
        spec=_spec(),
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(secret_values=list(config.secret_values())),
    )
    assert isinstance(target, KubernetesTarget)
    target.cleanup()


@pytest.mark.docker
def test_resumed_pipeline_with_kubernetes_target_writes_passing_kubernetes_report(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work, _remote = _init_gitops_repo(tmp_path)
    buildctl_bin, _build_log = _make_buildctl_stub(tmp_path)
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\n", encoding="utf-8")
    workspace_holder: dict[str, Any] = {"service": "pingpong"}
    with (
        _pingpong_app_server(kafka_bootstrap) as (_url, _state, app_port),
        _argo_stub(
            revision_fn=lambda: _run_git(work, "rev-parse", "HEAD").stdout.strip(),
            revisions_fn=lambda: [
                "0.1.0",
                _run_git(work, "rev-parse", "HEAD").stdout.strip(),
            ],
            include_revision=False,
        ) as (
            argo_url,
            _requests,
        ),
    ):
        for key, value in (
            ("FACTORY_TARGET", "kubernetes"),
            ("FACTORY_GITOPS_REPO", str(work)),
            ("FACTORY_GITOPS_BRANCH", "main"),
            ("FACTORY_GITOPS_REMOTE", "origin"),
            ("FACTORY_GITOPS_TOKEN", GITOPS_TOKEN),
            ("FACTORY_GITOPS_USER", "oauth2"),
            ("FACTORY_REGISTRY", REGISTRY),
            ("FACTORY_BUILDKIT_ADDR", BUILDKIT_ADDR),
            ("FACTORY_BUILDCTL_BIN", str(buildctl_bin)),
            ("FACTORY_KUBECONFIG", str(kubeconfig)),
            ("FACTORY_ARGOCD_URL", argo_url),
            ("FACTORY_ARGOCD_TOKEN", ARGOCD_TOKEN),
            ("FACTORY_ARGOCD_APP", "pingpong-test"),
            ("FACTORY_ARGOCD_VERIFY_TLS", "false"),
            ("KAFKA_BOOTSTRAP_SERVERS", kafka_bootstrap),
            ("KAFKA_SASL_PASSWORD", KAFKA_SECRET_PASSWORD),
        ):
            monkeypatch.setenv(key, value)
        monkeypatch.setenv("FACTORY_SCENARIO", "default")
        run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
        approve(run_id, capsys)
        target_holder: list[KubernetesTarget] = []

        def factory(**kwargs: Any) -> KubernetesTarget:
            workspace_holder["workspace"] = kwargs["workspace"]
            target = KubernetesTarget(
                config=kwargs["config"],
                workspace=kwargs["workspace"],
                run_dir=kwargs["run_dir"],
                run_id=kwargs["run_id"],
                spec=kwargs["spec"],
                limits=kwargs["limits"],
                redactor=kwargs["redactor"],
                kubectl_client=_FakeKubectlClient(
                    port=app_port,
                    digest=BUILD_DIGEST,
                    workspace_holder=workspace_holder,
                ),
            )
            target_holder.append(target)
            return target

        monkeypatch.setattr(resume_module, "make_release_target", factory)
        code, out, err = resume(run_id, capsys)
        assert code == 0, (out, err)
        assert "status: completed" in out
        assert target_holder and target_holder[0]._port_forward is None

    report_doc = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    report_schema = json.loads(
        (REPO_ROOT / "contracts" / "report.schema.json").read_text(encoding="utf-8")
    )
    assert not list(Draft202012Validator(report_schema).iter_errors(report_doc))
    assert report_doc["overall"] == "pass"
    assert report_doc["target"] == {"kind": "kubernetes", "namespace": "pingpong-test"}
    assert report_doc["manual_edits"] == {"count": 0, "entries": []}
    assert [gate["gate_id"] for gate in report_doc["gates"]] == [
        "G1",
        "G2",
        "G3",
        "G4",
        "G5",
        "G6",
        "G7",
        "G8",
        "G9",
    ]
    assert all(gate["status"] == "pass" for gate in report_doc["gates"])
    g7 = next(gate for gate in report_doc["gates"] if gate["gate_id"] == "G7")
    assert g7["facts"]["target_kind"] == "kubernetes"
    assert g7["facts"]["sync_revision"] == g7["facts"]["release_commit"]
    assert g7["facts"]["image_digest"] == BUILD_DIGEST
    assert g7["facts"]["g6_image_digest"] == BUILD_DIGEST
    assert g7["facts"]["ready_replicas"] == 1
    g9 = next(gate for gate in report_doc["gates"] if gate["gate_id"] == "G9")
    assert g9["facts"]["dashboard_configmap_applied"] is True
    assert g9["facts"]["dashboard_configmap_name"] == "pingpong-dashboard"
    assert g9["facts"]["namespace"] == "pingpong-test"
    conn = connect(run_dir)
    try:
        calls = rows(conn, "SELECT stage FROM model_calls ORDER BY id")
        assert {item["stage"] for item in calls} == {"spec_gate", "planner", "builder"}
        tools = rows(conn, "SELECT stage FROM tool_calls ORDER BY id")
        assert {item["stage"] for item in tools} == {"builder"}
    finally:
        conn.close()
    forbidden = (
        GITOPS_TOKEN,
        ARGOCD_TOKEN,
        KAFKA_SECRET_PASSWORD,
        REGISTRY,
        BUILDKIT_ADDR,
        argo_url,
    )
    assert all(item not in out and item not in err for item in forbidden)
    assert scan_sensitive_text(out) == []
    assert scan_sensitive_text(err) == []
    for path in sorted(run_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(run_dir).as_posix()
        data = path.read_bytes()
        for secret in forbidden:
            assert secret.encode() not in data, (relative, secret)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        assert scan_sensitive_text(text) == [], relative
    assert scan_sensitive_text((run_dir / "report.json").read_text(encoding="utf-8")) == []


def test_kubernetes_target_rejects_symlink_release_path_and_invalid_branch_config(
    tmp_path: Path,
) -> None:
    workspace, spec = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "run",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    work, _remote = _init_gitops_repo(tmp_path)
    release_dir = work / "apps" / "factory" / "pingpong-test"
    release_dir.mkdir(parents=True)
    (release_dir / "values.yaml").symlink_to(work / "README.md")
    _run_git(work, "add", "apps/factory/pingpong-test/values.yaml")
    _run_git(work, "commit", "-m", "tracked symlink")
    buildctl_bin, _build_log = _make_buildctl_stub(tmp_path)
    config = _lab_config(
        tmp_path=tmp_path,
        gitops_repo=work,
        argocd_url="http://127.0.0.1:1",
        buildctl_bin=buildctl_bin,
        kafka_bootstrap="127.0.0.1:1",
        kubeconfig=tmp_path / "kubeconfig",
    )
    target = KubernetesTarget(
        config=config,
        workspace=workspace,
        run_dir=tmp_path / "symlink-run",
        run_id="run-1",
        spec=spec,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(secret_values=list(config.secret_values())),
        kubectl_client=_FakeKubectlClient(
            port=1,
            digest=BUILD_DIGEST,
            workspace_holder={"workspace": workspace, "service": "pingpong"},
        ),
    )
    build = BuildImageResult(ok=True, image_digest=BUILD_DIGEST, image_tag="sha-" + "a" * 64)
    readme_before = (work / "README.md").read_text(encoding="utf-8")
    result = target.deploy(build)
    assert result.ok is False
    assert "symlink" in result.facts["error"]
    assert (work / "README.md").read_text(encoding="utf-8") == readme_before
    for field, value in (
        ("gitops_branch", "-bad-branch"),
        ("gitops_branch", "has space"),
        ("gitops_remote", "--upload-pack=evil"),
    ):
        bad_config = config.model_copy(update={field: value})
        with pytest.raises(ReleaseTargetUnavailable):
            KubernetesTarget(
                config=bad_config,
                workspace=workspace,
                run_dir=tmp_path / "bad-config-run",
                run_id="run-1",
                spec=spec,
                limits=LimitTracker(RunLimits()),
                redactor=Redactor(),
                kubectl_client=_FakeKubectlClient(
                    port=1,
                    digest=BUILD_DIGEST,
                    workspace_holder={"workspace": workspace, "service": "pingpong"},
                ),
            )


def test_release_values_schema_accepts_digit_leading_env_keys() -> None:
    schema = json.loads(
        (REPO_ROOT / "contracts" / "release-values.schema.json").read_text(encoding="utf-8")
    )
    document = {
        "serviceName": "3d-service",
        "image": {"tag": "sha-" + "a" * 64, "digest": BUILD_DIGEST},
        "config": {"3D_SERVICE_API_HOST": "0.0.0.0"},
        "dashboard": {"uid": "3d_service-overview", "panels": []},
    }
    assert not list(Draft202012Validator(schema).iter_errors(document))


def test_deploy_works_with_non_default_branch_and_remote(tmp_path: Path) -> None:
    workspace, spec = _render_workspace(
        PINGPONG_DIR,
        tmp_path / "run",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    )
    remote = tmp_path / "gitops-remote.git"
    work = tmp_path / "gitops-work"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "develop", str(work)], check=True, capture_output=True)
    _run_git(work, "config", "user.email", "test@example.invalid")
    _run_git(work, "config", "user.name", "Test")
    (work / "README.md").write_text("# GitOps\n", encoding="utf-8")
    _run_git(work, "add", "README.md")
    _run_git(work, "commit", "-m", "init")
    _run_git(work, "remote", "add", "lab", str(remote))
    _run_git(work, "push", "-u", "lab", "develop")
    buildctl_bin, _build_log = _make_buildctl_stub(tmp_path)
    config = _lab_config(
        tmp_path=tmp_path,
        gitops_repo=work,
        argocd_url="http://127.0.0.1:1",
        buildctl_bin=buildctl_bin,
        kafka_bootstrap="127.0.0.1:1",
        kubeconfig=tmp_path / "kubeconfig",
    ).model_copy(update={"gitops_branch": "develop", "gitops_remote": "lab"})
    target = KubernetesTarget(
        config=config,
        workspace=workspace,
        run_dir=tmp_path / "branch-run",
        run_id="run-1",
        spec=spec,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(secret_values=list(config.secret_values())),
        kubectl_client=_FakeKubectlClient(
            port=1,
            digest=BUILD_DIGEST,
            workspace_holder={"workspace": workspace, "service": "pingpong"},
        ),
    )
    result = target.deploy(
        BuildImageResult(ok=True, image_digest=BUILD_DIGEST, image_tag="sha-" + "a" * 64)
    )
    assert result.ok is True
    remote_files = _run_git(remote, "show", "develop:apps/factory/pingpong-test/values.yaml")
    assert yaml.safe_load(remote_files.stdout)["serviceName"] == "pingpong"


def test_command_result_keeps_stdout_separate_from_stderr_warnings() -> None:
    result = run_command(
        [
            sys.executable,
            "-c",
            "import json, sys; print(json.dumps({'ok': True})); "
            "sys.stderr.write('warning: minor-version skew\\n')",
        ],
        timeout_s=5.0,
        redactor=Redactor(),
    )
    assert result.ok is True
    assert result.stdout.strip() == '{"ok": true}'
    assert "minor-version skew" in result.stderr
    assert "minor-version skew" in result.output


def test_real_port_forward_ready_close_early_exit_and_timeout(tmp_path: Path) -> None:
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\n", encoding="utf-8")
    log_path = tmp_path / "pf-calls.jsonl"
    ready_script = tmp_path / "kubectl-pf-ready.py"
    ready_script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, socket, sys, time\n"
        "args = sys.argv[1:]\n"
        f"pathlib.Path({str(log_path)!r}).open('a').write(json.dumps({{"
        "'argv': args, 'has_factory_env': any(k.startswith('FACTORY_') for k in os.environ)"
        "}) + '\\n')\n"
        "port = int(next(a for a in args if a.endswith(':80')).split(':')[0])\n"
        "sock = socket.socket()\n"
        "sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "sock.bind(('127.0.0.1', port))\n"
        "sock.listen(5)\n"
        "while True:\n"
        "    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    ready_script.chmod(0o755)
    port = free_port()
    client = KubectlCliClient(
        kubeconfig=kubeconfig, kubectl_bin=str(ready_script), redactor=Redactor()
    )
    handle = client.open_port_forward(
        namespace="pingpong-test", service="pingpong", local_port=port, timeout_s=3.0
    )
    assert handle.local_port == port
    with socket.create_connection(("127.0.0.1", port), timeout=1.0):
        pass
    calls = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(calls) == 1
    argv = calls[0]["argv"]
    assert calls[0]["has_factory_env"] is False
    assert argv[:2] == ["--kubeconfig", str(kubeconfig)]
    assert "port-forward" in argv
    assert "svc/pingpong" in argv
    assert f"{port}:80" in argv
    assert "--address" in argv and "127.0.0.1" in argv
    assert not any(
        token in argv for token in ("apply", "delete", "patch", "scale", "edit", "create")
    )
    assert isinstance(handle, CliPortForwardHandle)
    process = handle.process
    handle.close()
    assert process.poll() is not None

    exit_script = tmp_path / "kubectl-pf-exit.py"
    exit_script.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n", encoding="utf-8")
    exit_script.chmod(0o755)
    exit_client = KubectlCliClient(
        kubeconfig=kubeconfig, kubectl_bin=str(exit_script), redactor=Redactor()
    )
    with pytest.raises(KubectlClientError, match="exited before listening"):
        exit_client.open_port_forward(
            namespace="pingpong-test", service="pingpong", local_port=free_port(), timeout_s=1.0
        )

    timeout_script = tmp_path / "kubectl-pf-timeout.py"
    timeout_script.write_text(
        "#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n", encoding="utf-8"
    )
    timeout_script.chmod(0o755)
    timeout_client = KubectlCliClient(
        kubeconfig=kubeconfig, kubectl_bin=str(timeout_script), redactor=Redactor()
    )
    with pytest.raises(KubectlClientError, match="did not become ready"):
        timeout_client.open_port_forward(
            namespace="pingpong-test",
            service="pingpong",
            local_port=free_port(),
            timeout_s=0.5,
        )


def test_make_config_redactor_masks_all_configured_lab_secrets() -> None:
    config = FactoryConfig(
        api_key="api-key-secret",
        gitops_token=GITOPS_TOKEN,
        argocd_token=ARGOCD_TOKEN,
        kafka_sasl_password=KAFKA_SECRET_PASSWORD,
        kafka_bootstrap_servers="broker.factory.test:9093",
        registry=REGISTRY,
        buildkit_addr=BUILDKIT_ADDR,
        argocd_url="https://argo.factory.test",
    )
    redactor = make_config_redactor(config)
    text = " ".join(config.secret_values())
    redacted = redactor.redact_text(text)
    for value in config.secret_values():
        assert value not in redacted


@pytest.mark.docker
def test_resumed_pipeline_with_unavailable_kubernetes_config_writes_failed_report(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FACTORY_TARGET", "kubernetes")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", kafka_bootstrap)
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys, note=f"approved broker {kafka_bootstrap}")
    code, out, err = resume(run_id, capsys)
    assert code == 1
    assert "status: failed" in out
    assert "target_unavailable" in err
    row = (
        connect(run_dir)
        .execute("SELECT status, error_code FROM runs WHERE run_id = ?", (run_id,))
        .fetchone()
    )
    assert row["status"] == "failed"
    assert row["error_code"] == "target_unavailable"
    report_path = run_dir / "report.json"
    assert report_path.is_file()
    report_doc = json.loads(report_path.read_text(encoding="utf-8"))
    report_schema = json.loads(
        (REPO_ROOT / "contracts" / "report.schema.json").read_text(encoding="utf-8")
    )
    assert not list(Draft202012Validator(report_schema).iter_errors(report_doc))
    assert report_doc["overall"] == "fail"
    assert report_doc["target"] == {"kind": "kubernetes", "namespace": "pingpong-test"}
    statuses = {gate["gate_id"]: gate["status"] for gate in report_doc["gates"]}
    assert statuses["G6"] == "fail"
    assert statuses["G7"] == "not_run"
    assert statuses["G8"] == "not_run"
    assert statuses["G9"] == "not_run"
    assert (run_dir / "report.md").is_file()
    assert (run_dir / "artifacts" / "release_verify" / "release_evidence.json").is_file()
    for relative in (
        "artifacts/human_gate/approval_record.json",
        "trace.jsonl",
        "report.json",
        "report.md",
    ):
        assert kafka_bootstrap not in (run_dir / relative).read_text(encoding="utf-8"), relative
