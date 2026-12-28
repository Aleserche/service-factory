from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.tools import (
    ProtectedFileViolation,
    ToolExecutor,
    build_workspace_tool_registry,
    check_protected_files,
    load_workspace_policy,
)
from service_factory.digest_vectors import verify_golden_digest_vectors
from service_factory.golden_path.manifest import (
    check_template_manifest_matches_pack,
    load_template_manifest,
    template_manifest_digest,
)
from service_factory.planner.models import Plan
from service_factory.render import TEMPLATES_DIR, RenderError, render_workspace
from service_factory.render import renderer as renderer_module
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import NormalizedSpec

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
ECHO_CHAIN_DIR = REPO_ROOT / "specs" / "echo-chain"
FIXTURES = {
    "pingpong": (
        PINGPONG_DIR,
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    ),
    "echo-chain": (
        ECHO_CHAIN_DIR,
        REPO_ROOT / "fixtures" / "scripted" / "echo-chain" / "planner" / "1.json",
    ),
}
REQUIRED_WORKSPACE_FILES = (
    "pyproject.toml",
    "uv.lock",
    "Dockerfile",
    ".dockerignore",
    ".gitignore",
    "Makefile",
    ".env.example",
    "README.md",
    "compose.yaml",
    "docs/architecture.md",
    ".github/workflows/ci.yml",
    "deploy/k8s/deployment.yaml",
    "deploy/k8s/service.yaml",
    "deploy/k8s/configmap.yaml",
    "deploy/k8s/dashboard-configmap.yaml",
    "src/__PKG__/bootstrap/app.py",
    "src/__PKG__/infrastructure/settings.py",
    "src/__PKG__/infrastructure/logging.py",
    "src/__PKG__/infrastructure/metrics.py",
    "src/__PKG__/infrastructure/problems.py",
    "src/__PKG__/application/contracts.py",
    "src/__PKG__/adapters/inbound/http.py",
    "src/__PKG__/adapters/outbound/kafka.py",
    "src/__PKG__/entrypoints/api.py",
    "tests/integration/conftest.py",
    "tests/integration/test_contract.py",
    "tests/integration/test_runtime_surfaces.py",
    "src/__PKG__/infrastructure/openapi.py",
    "tests/fixtures/dod_checks.json",
)


def _render(spec_key: str, run_root: Path, *, manifest: Any = None) -> Any:
    spec_dir, planner_fixture = FIXTURES[spec_key]
    golden = manifest if manifest is not None else load_template_manifest()
    validated = run_deterministic_validation(spec_dir, golden)
    assert validated.spec is not None, validated.errors
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    plan_payload = json.loads(planner_fixture.read_text(encoding="utf-8"))["structured"]["plan"]
    plan = Plan.model_validate(plan_payload)
    return render_workspace(
        spec=spec,
        plan=plan,
        manifest=golden,
        run_dir=run_root,
        redactor=Redactor(),
    )


def _file_map(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_template_manifest_matches_pack_and_vectors() -> None:
    manifest = load_template_manifest()
    assert manifest.template_version == "0.4.0"
    assert manifest.template_files
    assert check_template_manifest_matches_pack(manifest=manifest) == []
    vectors = verify_golden_digest_vectors()
    assert set(vectors) == {"pingpong", "echo-chain"}
    for results in vectors.values():
        assert results["template_manifest_digest"] == template_manifest_digest(manifest)


def test_render_pingpong_and_echo_chain_service_agnostic_assets(tmp_path: Path) -> None:
    rendered: dict[str, Any] = {}
    for spec_key, name, package in (
        ("pingpong", "pingpong", "pingpong"),
        ("echo-chain", "echo-chain", "echo_chain"),
    ):
        result = _render(spec_key, tmp_path / spec_key)
        workspace = result.workspace_root
        rendered[spec_key] = result
        assert workspace == tmp_path / spec_key / "workspace" / name
        for relative in REQUIRED_WORKSPACE_FILES:
            assert (workspace / relative.replace("__PKG__", package)).is_file(), relative

        app = (workspace / "src" / package / "bootstrap" / "app.py").read_text(encoding="utf-8")
        assert "FastAPI" in app
        assert "application/problem+json" in app
        assert "KafkaPublisherAdapter" in app
        assert "create_router" in app
        assert "EVENT_PUBLISH" not in app

        settings = (workspace / "src" / package / "infrastructure" / "settings.py").read_text(
            encoding="utf-8"
        )
        assert "pydantic_settings" in settings
        assert "KAFKA_BOOTSTRAP_SERVERS" in settings
        assert f'env_prefix="{name.upper().replace("-", "_")}_"' in settings
        assert "api_port: int = 8000" in settings

        logging_py = (workspace / "src" / package / "infrastructure" / "logging.py").read_text(
            encoding="utf-8"
        )
        assert "structlog" in logging_py
        assert "JSONRenderer" in logging_py

        metrics_py = (workspace / "src" / package / "infrastructure" / "metrics.py").read_text(
            encoding="utf-8"
        )
        for label in ("http_requests_total", "events_produced_total"):
            assert label in metrics_py
        if spec_key == "echo-chain":
            assert "events_consumed_total" in metrics_py
        else:
            assert "events_consumed_total" not in metrics_py
        assert f'SERVICE_NAME = "{name}"' in metrics_py
        assert "HTTP_SERIES" in metrics_py
        assert "EVENT_SERIES" in metrics_py
        assert "_init_series()" in metrics_py
        env_example = (workspace / ".env.example").read_text(encoding="utf-8")
        if spec_key == "echo-chain":
            assert f"{name.upper().replace('-', '_')}_CONSUMER_METRICS_PORT=" in env_example
        else:
            assert "CONSUMER_METRICS_PORT" not in env_example
            assert "CONSUMER_METRICS_PORT" not in (workspace / "compose.yaml").read_text(
                encoding="utf-8"
            )

        contracts = (workspace / "src" / package / "application" / "contracts.py").read_text(
            encoding="utf-8"
        )
        assert "class EventPublisher(Protocol):" in contracts
        assert "class EventPublishError" in contracts

        http_py = (workspace / "src" / package / "adapters" / "inbound" / "http.py").read_text(
            encoding="utf-8"
        )
        assert "class BaseModel" not in http_py
        assert "BaseModel" in http_py
        assert "create_router" in http_py

        kafka_py = (workspace / "src" / package / "adapters" / "outbound" / "kafka.py").read_text(
            encoding="utf-8"
        )
        assert "EVENT_TOPICS" in kafka_py
        assert "build_envelope" in kafka_py
        assert "KafkaPublisherAdapter" in kafka_py
        if spec_key == "echo-chain":
            assert "EVENT_SCHEMAS" in kafka_py
            assert "KafkaEventConsumer" in kafka_py
            assert "enable.auto.commit" in kafka_py
        else:
            assert "EVENT_SCHEMAS" not in kafka_py
            assert "KafkaEventConsumer" not in kafka_py

        dockerfile = (workspace / "Dockerfile").read_text(encoding="utf-8")
        assert " AS builder" in dockerfile
        assert "useradd" in dockerfile
        assert "USER appuser" in dockerfile
        assert "uv sync --frozen --no-dev" in dockerfile

        compose = (workspace / "compose.yaml").read_text(encoding="utf-8")
        assert "apache/kafka:4.3.2" in compose
        assert "127.0.0.1:${API_HOST_PORT:-8000}:8000" in compose
        assert "127.0.0.1:${KAFKA_HOST_PORT:-9092}:9092" in compose
        assert "healthcheck:" in compose

        deployment = (workspace / "deploy" / "k8s" / "deployment.yaml").read_text(encoding="utf-8")
        assert f"app.kubernetes.io/name: {name}" in deployment
        assert "image: factory/" in deployment
        assert 'prometheus.io/scrape: "true"' in deployment
        assert "name: kafka-connection" in deployment
        assert "/health/ready" in deployment
        assert "/health/live" in deployment
        dashboard_config = (workspace / "deploy" / "k8s" / "dashboard-configmap.yaml").read_text(
            encoding="utf-8"
        )
        assert 'grafana_dashboard: "1"' in dashboard_config
        assert f"{name}-dashboard.json" in dashboard_config

        dashboard = json.loads(
            (workspace / "dashboards" / f"{name}.json").read_text(encoding="utf-8")
        )
        expressions = " ".join(
            target["expr"] for panel in dashboard["panels"] for target in panel["targets"]
        )
        assert "http_requests_total" in expressions
        assert name in expressions
        assert "events_produced_total" in expressions

        dod_fixture = json.loads(
            (workspace / "tests" / "fixtures" / "dod_checks.json").read_text(encoding="utf-8")
        )
        assert dod_fixture["service_name"] == name
        assert len(dod_fixture["checks"]) == 2

        ci = (workspace / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        assert "uv sync --frozen" in ci
        assert "pytest tests/integration" in ci

        policy = load_workspace_policy(workspace)
        assert policy.writable_globs == [
            f"src/{package}/domain/**",
            f"src/{package}/application/use_cases/**",
            "tests/unit/**",
        ]
        assert check_protected_files(workspace, policy) == []
        assert ".factory/protected_manifest.json" not in result.protected_files
        assert all(not path.startswith(".factory/") for path in result.protected_files)
        assert all(not path.startswith(".ruff_cache/") for path in result.protected_files)
        assert not list((workspace / "tests" / "unit").iterdir())
        assert not list((workspace / "src" / package / "domain").iterdir())
        assert not list((workspace / "src" / package / "application" / "use_cases").iterdir())

    echo_workspace = rendered["echo-chain"].workspace_root
    echo_consumer = (
        echo_workspace / "src" / "echo_chain" / "entrypoints" / "consumer.py"
    ).read_text(encoding="utf-8")
    assert "HandleEchoRequestedHandler" in echo_consumer
    assert "CONSUMED_TOPICS" in echo_consumer
    echo_http = (
        echo_workspace / "src" / "echo_chain" / "adapters" / "inbound" / "http.py"
    ).read_text(encoding="utf-8")
    assert '"/echo"' in echo_http
    assert "AcceptEchoHandler" in echo_http
    echo_contracts = (
        echo_workspace / "src" / "echo_chain" / "application" / "contracts.py"
    ).read_text(encoding="utf-8")
    assert "publish_echo_requested" in echo_contracts
    assert "publish_echo_completed" in echo_contracts
    echo_dashboard = json.loads(
        (echo_workspace / "dashboards" / "echo-chain.json").read_text(encoding="utf-8")
    )
    echo_expressions = " ".join(
        target["expr"] for panel in echo_dashboard["panels"] for target in panel["targets"]
    )
    assert "echo-chain.requests.v1" in echo_expressions
    assert "echo-chain.results.v1" in echo_expressions
    assert "echo.requested" in echo_expressions
    assert "echo.completed" in echo_expressions

    ping_workspace = rendered["pingpong"].workspace_root
    assert not (ping_workspace / "src" / "pingpong" / "entrypoints" / "consumer.py").exists()
    ping_kafka = (
        ping_workspace / "src" / "pingpong" / "adapters" / "outbound" / "kafka.py"
    ).read_text(encoding="utf-8")
    assert "pingpong.pongs.v1" in ping_kafka
    assert "EVENT_SCHEMAS" not in ping_kafka
    ping_dashboard = json.loads(
        (ping_workspace / "dashboards" / "pingpong.json").read_text(encoding="utf-8")
    )
    ping_expressions = " ".join(
        target["expr"] for panel in ping_dashboard["panels"] for target in panel["targets"]
    )
    assert "pingpong.pongs.v1" in ping_expressions
    assert "pong" in ping_expressions


def test_render_max_length_identifiers_stays_within_line_limit(tmp_path: Path) -> None:
    manifest = load_template_manifest()
    use_case = "use_case_" + "a" * 11
    produced_handler = "publish_" + "b" * 14
    consumed_handler = "consume_" + "c" * 14
    assert len(use_case) == 20
    assert len(produced_handler) == 22
    assert len(consumed_handler) == 22

    for spec_key in ("pingpong", "echo-chain"):
        spec_dir, planner_fixture = FIXTURES[spec_key]
        validated = run_deterministic_validation(spec_dir, manifest)
        assert validated.spec is not None, validated.errors
        spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
        payload = json.loads(planner_fixture.read_text(encoding="utf-8"))["structured"]["plan"]
        for operation in payload["operations"]:
            operation["use_case"] = use_case
        for event in payload["events"]:
            event["handler"] = consumed_handler if event["role"] == "consumed" else produced_handler
        plan = Plan.model_validate(payload)
        result = render_workspace(
            spec=spec,
            plan=plan,
            manifest=manifest,
            run_dir=tmp_path / f"max-identifiers-{spec_key}",
            redactor=Redactor(),
        )
        python_files = sorted(result.workspace_root.rglob("*.py"))
        assert python_files
        for path in python_files:
            relative = path.relative_to(result.workspace_root).as_posix()
            for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                assert len(line) <= 100, f"{relative}:{line_number} is {len(line)} chars"
        policy = load_workspace_policy(result.workspace_root)
        assert check_protected_files(result.workspace_root, policy) == []


def test_render_refuses_template_manifest_drift_before_creating_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    templates_copy = tmp_path / "templates"
    shutil.copytree(TEMPLATES_DIR, templates_copy)
    readme = templates_copy / "README.md.j2"
    readme.write_text(readme.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    monkeypatch.setattr(renderer_module, "TEMPLATES_DIR", templates_copy)
    run_root = tmp_path / "run"
    with pytest.raises(RenderError, match="template manifest drift"):
        _render("pingpong", run_root)
    assert not (run_root / "workspace").exists()


def test_render_accepts_valid_spec_without_smoke_capture(tmp_path: Path) -> None:
    spec_dir = tmp_path / "captureless-spec"
    shutil.copytree(PINGPONG_DIR, spec_dir)
    spec_path = spec_dir / "spec.yaml"
    document = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    document["dod"][0].pop("capture", None)
    kafka_check = document["dod"][1]
    kafka_check.pop("key", None)
    kafka_check["match"] = {"data.message": "ping ${run_marker}"}
    spec_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    validated = run_deterministic_validation(spec_dir)
    assert validated.errors == []
    assert validated.spec is not None
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    planner_payload = json.loads(
        (REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json").read_text(
            encoding="utf-8"
        )
    )["structured"]["plan"]
    plan = Plan.model_validate(planner_payload).model_copy(
        update={"spec_digest": validated.spec_digest}
    )
    rendered = render_workspace(
        spec=spec,
        plan=plan,
        manifest=load_template_manifest(),
        run_dir=tmp_path / "captureless-run",
        redactor=Redactor(),
    )
    test_source = (
        rendered.workspace_root / "tests" / "integration" / "test_contract.py"
    ).read_text(encoding="utf-8")
    assert "dod_checks.json" in test_source
    assert 'SMOKE_CAPTURES: dict[str, str] = dict(_SMOKE_CHECK.get("capture", {}))' in (test_source)
    assert "key, marker_matches = _event_correlation(HTTP_EVENT_TYPE, captures)" in test_source
    compile(test_source, "test_contract.py", "exec")


def test_renderer_is_deterministic_and_policy_blocks_forbidden_writes(tmp_path: Path) -> None:
    first = _render("pingpong", tmp_path / "first")
    second = _render("pingpong", tmp_path / "second")
    assert _file_map(first.workspace_root) == _file_map(second.workspace_root)
    assert first.protected_files == second.protected_files

    workspace = first.workspace_root
    policy = load_workspace_policy(workspace)
    run_dir = tmp_path / "run"
    store = RunStore(run_dir / "state.sqlite3")
    store.create_run("run-1", "pingpong", "scripted", "0.1.0")
    try:
        executor = ToolExecutor(
            registry=build_workspace_tool_registry(),
            store=store,
            run_id="run-1",
            stage="builder",
            limits=LimitTracker(RunLimits()),
            metrics=HarnessMetrics(),
            redactor=Redactor(),
            workspace=workspace,
            policy=policy,
            allowlist=["list_files", "read_file", "write_file", "finish_stage"],
        )
        with pytest.raises(ProtectedFileViolation):
            executor.execute(
                "write_file", {"path": "Dockerfile", "content": "FROM scratch\n"}, call_sequence=1
            )
        rejected = executor.execute(
            "write_file",
            {"path": "src/pingpong/adapters/inbound/evil.py", "content": "x = 1\n"},
            call_sequence=2,
        )
        assert rejected["ok"] is False
        assert rejected["error"]["code"] == "path_rejected"
        assert check_protected_files(workspace, policy) == []
    finally:
        store.close()
