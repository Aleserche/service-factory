from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from factory_harness.redaction import Redactor
from service_factory.gates.runner import _FACTORY_CONTRACT_TEST_NODES
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.planner.models import Plan, PlannedEvent, PlannedOperation
from service_factory.render import render_workspace
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import (
    ApiOperation,
    ApiResponse,
    EventSpec,
    HttpSmokeCheck,
    KafkaEventCheck,
    NormalizedSpec,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_TEST_REL = "tests/integration/test_runtime_surfaces.py"
SPEC_FIXTURES = {
    "pingpong": (
        REPO_ROOT / "specs" / "pingpong",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
        "default",
    ),
    "echo-chain": (
        REPO_ROOT / "specs" / "echo-chain",
        REPO_ROOT / "fixtures" / "scripted" / "echo-chain" / "planner" / "1.json",
        "echo-chain",
    ),
}


def _apply_builder(workspace: Path, scenario: str) -> None:
    builder_dir = REPO_ROOT / "fixtures" / "scripted" / scenario / "builder"
    for fixture in sorted(builder_dir.glob("*.json")):
        payload = json.loads(fixture.read_text(encoding="utf-8"))
        for call in payload.get("tool_calls", []):
            function = call.get("function", {})
            if function.get("name") != "write_file":
                continue
            arguments = json.loads(function["arguments"])
            target = workspace / arguments["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(arguments["content"], encoding="utf-8")


def _render(
    spec_key: str,
    tmp_path: Path,
    *,
    mutate: Callable[[Path], None] | None = None,
) -> Path:
    spec_dir, planner_fixture, scenario = SPEC_FIXTURES[spec_key]
    manifest = load_template_manifest()
    validated = run_deterministic_validation(spec_dir, manifest)
    assert validated.spec is not None, validated.errors
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    plan_payload = json.loads(planner_fixture.read_text(encoding="utf-8"))["structured"]["plan"]
    plan = Plan.model_validate(plan_payload)
    workspace = render_workspace(
        spec=spec,
        plan=plan,
        manifest=manifest,
        run_dir=tmp_path / f"{spec_key}-run",
        redactor=Redactor(),
    ).workspace_root
    _apply_builder(workspace, scenario)
    if mutate is not None:
        mutate(workspace)
    return workspace


def _run_pytest(workspace: Path, node: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(workspace / "src")
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", node, "-p", "no:cacheprovider"],
        cwd=workspace,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture(scope="module")
def pingpong_workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _render("pingpong", tmp_path_factory.mktemp("m01-pingpong"))


@pytest.mark.parametrize("spec_key", ["pingpong", "echo-chain"])
def test_generated_runtime_contract_tests_pass(spec_key: str, tmp_path: Path) -> None:
    workspace = _render(spec_key, tmp_path)
    result = _run_pytest(workspace, RUNTIME_TEST_REL)
    assert result.returncode == 0, result.stdout + result.stderr


def _mutate_text(relative: str, old: str, new: str) -> Callable[[Path], None]:
    def mutate(workspace: Path) -> None:
        target = workspace / relative
        source = target.read_text(encoding="utf-8")
        assert old in source
        updated = source.replace(old, new, 1)
        assert updated != source
        target.write_text(updated, encoding="utf-8")

    return mutate


_PER_RECORD_WAIT = (
    "        if not delivery.done.wait(self._delivery_timeout_seconds):\n"
    "            with self._pending_lock:\n"
    "                self._pending.discard(delivery)\n"
    "            raise EventPublishError("
    '"event publish timed out", reason="delivery_timeout")\n'
    "        if delivery.error is not None:\n"
    '            reason = "publisher_failed" if self._poller_failed.is_set() '
    'else "delivery_error"\n'
    '            raise EventPublishError("event publish failed", reason=reason)\n'
)
_KAFKA_REL = "src/pingpong/adapters/outbound/kafka.py"
_METRICS_REL = "src/pingpong/infrastructure/metrics.py"
_APP_REL = "src/pingpong/bootstrap/app.py"
_HANDLER_REL = "src/pingpong/application/use_cases/publish_pong/handler.py"

MUTATIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "producer-wide-flush",
        _KAFKA_REL,
        _PER_RECORD_WAIT,
        "        remaining = self._producer.flush(self._delivery_timeout_seconds)\n"
        "        if remaining > 0 or delivery.error is not None:\n"
        "            raise EventPublishError(\n"
        '                "event publish failed", reason="delivery_error"\n'
        "            )\n",
        "tests/integration/test_runtime_surfaces.py::test_kafka_publish_waits_for_per_record_ack",
    ),
    (
        "publish-before-acknowledgement",
        _KAFKA_REL,
        _PER_RECORD_WAIT,
        "        if delivery.error is not None:\n"
        '            reason = "publisher_failed" if self._poller_failed.is_set() '
        'else "delivery_error"\n'
        '            raise EventPublishError("event publish failed", reason=reason)\n',
        "tests/integration/test_runtime_surfaces.py::test_kafka_publish_waits_for_per_record_ack",
    ),
    (
        "foreign-record-dependency",
        _KAFKA_REL,
        "        delivery = _Delivery()\n",
        '        delivery = getattr(self, "_shared_delivery", None)\n'
        "        if delivery is None:\n"
        "            delivery = _Delivery()\n"
        "            self._shared_delivery = delivery\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_kafka_publish_isolated_from_foreign_pending_record",
    ),
    (
        "duplicate-record-publish",
        _KAFKA_REL,
        "            self._producer.produce(\n"
        "                topic=topic,\n"
        '                key=key.encode("utf-8"),\n'
        "                value=payload,\n"
        "                on_delivery=on_delivery,\n"
        "            )\n",
        "            self._producer.produce(\n"
        "                topic=topic,\n"
        '                key=key.encode("utf-8"),\n'
        "                value=payload,\n"
        "                on_delivery=on_delivery,\n"
        "            )\n"
        "            self._producer.produce(\n"
        "                topic=topic,\n"
        '                key=key.encode("utf-8"),\n'
        "                value=payload,\n"
        "                on_delivery=on_delivery,\n"
        "            )\n",
        "tests/integration/test_runtime_surfaces.py::test_kafka_publish_creates_exactly_one_record",
    ),
    (
        "callback-poller-not-started",
        _KAFKA_REL,
        "        self._poller.start()\n",
        "        pass\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_kafka_publish_services_callbacks_through_poll_loop",
    ),
    (
        "http-202-before-publish",
        _HANDLER_REL,
        "        self._publisher.publish_pong(\n"
        "            PongData(ping_id=ping_id, message=message, ponged_at=_utc_now()),\n"
        "            key=ping_id,\n"
        "        )\n",
        "        import threading\n"
        "\n"
        "        threading.Thread(\n"
        "            target=self._publisher.publish_pong,\n"
        "            args=(\n"
        "                PongData(ping_id=ping_id, message=message, ponged_at=_utc_now()),\n"
        "            ),\n"
        '            kwargs={"key": ping_id},\n'
        "        ).start()\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_http_response_waits_for_publish_and_publishes_once",
    ),
    (
        "topic-blind-readiness",
        _KAFKA_REL,
        "        for topic in OUTPUT_TOPICS:\n",
        "        for topic in []:\n",
        "tests/integration/test_runtime_surfaces.py::test_ready_rejects_unusable_output_topic",
    ),
    (
        "raw-route-label",
        _METRICS_REL,
        "    normalized_route = normalize_route(route)\n",
        "    normalized_route = route\n",
        "tests/integration/test_runtime_surfaces.py::test_http_metric_labels_are_bounded",
    ),
    (
        "unbounded-method-label",
        _METRICS_REL,
        "    normalized_method = normalize_method(method)\n",
        "    normalized_method = method.upper()\n",
        "tests/integration/test_runtime_surfaces.py::test_http_metric_labels_are_bounded",
    ),
    (
        "http-500-missing-from-metrics",
        _APP_REL,
        "        route_path = _metric_route_for_scope(scope)\n"
        '        if route_path == "/metrics":\n',
        "        route_path = _metric_route_for_scope(scope)\n"
        '        if status == 500 or route_path == "/metrics":\n',
        "tests/integration/test_runtime_surfaces.py::test_http_internal_errors_are_recorded",
    ),
    (
        "weakened-served-openapi",
        _APP_REL,
        "    def openapi(self) -> dict[str, Any]:\n        return OPENAPI_CONTRACT\n",
        "    def openapi(self) -> dict[str, Any]:\n        return super().openapi()\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_served_openapi_matches_generated_contract",
    ),
)


@pytest.mark.parametrize(
    ("mutation", "relative", "old", "new", "node"),
    MUTATIONS,
    ids=[row[0] for row in MUTATIONS],
)
def test_targeted_mutations_are_detected(
    mutation: str,
    relative: str,
    old: str,
    new: str,
    node: str,
    tmp_path: Path,
) -> None:
    del mutation
    workspace = _render("pingpong", tmp_path, mutate=_mutate_text(relative, old, new))
    result = _run_pytest(workspace, node)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 failed" in result.stdout


def test_required_factory_nodes_exist_in_generated_contract_tests(
    pingpong_workspace: Path,
) -> None:
    contract = (pingpong_workspace / "tests" / "integration" / "test_contract.py").read_text(
        encoding="utf-8"
    )
    runtime = (pingpong_workspace / RUNTIME_TEST_REL).read_text(encoding="utf-8")
    combined = contract + runtime
    for node in _FACTORY_CONTRACT_TEST_NODES:
        function_name = node.split("::", 1)[1]
        assert f"def {function_name}(" in combined, node


@pytest.mark.parametrize("spec_key", ["pingpong", "echo-chain"])
def test_output_topics_cover_all_publishable_event_topics(spec_key: str, tmp_path: Path) -> None:
    workspace = _render(spec_key, tmp_path)
    spec_dir = SPEC_FIXTURES[spec_key][0]
    validated = run_deterministic_validation(spec_dir, load_template_manifest())
    assert validated.spec is not None
    source = (
        workspace / "src" / spec_key.replace("-", "_") / "adapters" / "outbound" / "kafka.py"
    ).read_text(encoding="utf-8")
    output_line = next(line for line in source.splitlines() if line.startswith("OUTPUT_TOPICS"))
    for event in validated.spec.events:
        assert f'"{event.topic}"' in output_line, event.topic


def test_consumer_scaffolding_is_conditional(tmp_path: Path) -> None:
    pingpong = _render("pingpong", tmp_path / "pingpong")
    echo_chain = _render("echo-chain", tmp_path / "echo-chain")
    ping_entrypoint = pingpong / "src" / "pingpong" / "entrypoints" / "consumer.py"
    echo_entrypoint = echo_chain / "src" / "echo_chain" / "entrypoints" / "consumer.py"
    assert not ping_entrypoint.exists()
    assert echo_entrypoint.is_file()
    ping_metrics = (pingpong / _METRICS_REL.replace("pingpong", "pingpong")).read_text(
        encoding="utf-8"
    )
    echo_metrics = (echo_chain / "src" / "echo_chain" / "infrastructure" / "metrics.py").read_text(
        encoding="utf-8"
    )
    assert "events_consumed_total" not in ping_metrics
    assert "events_consumed_total" in echo_metrics
    ping_settings = (pingpong / "src" / "pingpong" / "infrastructure" / "settings.py").read_text(
        encoding="utf-8"
    )
    echo_settings = (
        echo_chain / "src" / "echo_chain" / "infrastructure" / "settings.py"
    ).read_text(encoding="utf-8")
    assert "consumer_metrics_port" not in ping_settings
    assert "consumer_metrics_port" in echo_settings


def test_runtime_tests_render_for_a_consumer_only_spec(tmp_path: Path) -> None:
    success_schema = {
        "type": "object",
        "required": ["job_id", "status"],
        "additionalProperties": False,
        "properties": {
            "job_id": {"type": "string", "format": "uuid"},
            "status": {"type": "string", "enum": ["accepted"]},
        },
    }
    spec = NormalizedSpec(
        service_name="consumer-only",
        purpose="Consumes a job event.",
        requires=["http_api", "kafka_consumer"],
        api=[
            ApiOperation(
                method="POST",
                path="/submit",
                operation_id="submit",
                request_schema={
                    "type": "object",
                    "required": ["value"],
                    "additionalProperties": False,
                    "properties": {"value": {"type": "string", "minLength": 1}},
                },
                responses=[
                    ApiResponse(
                        status_code=202,
                        content_type="application/json",
                        body_schema=success_schema,
                    ),
                    ApiResponse(
                        status_code=422,
                        content_type="application/problem+json",
                        body_schema={"type": "object"},
                    ),
                ],
            )
        ],
        events=[
            EventSpec(
                name="job",
                role="consumed",
                topic="consumer-only.jobs.v1",
                key="job_id",
                schema_version=1,
                payload_schema={
                    "type": "object",
                    "required": ["job_id", "value"],
                    "properties": {
                        "job_id": {"type": "string"},
                        "value": {"type": "string"},
                    },
                },
            )
        ],
        dod=[
            HttpSmokeCheck(
                id="accept",
                method="POST",
                path="/submit",
                request_body={"value": "demo"},
                expect_status=202,
                expect_json_fields={"status": "accepted"},
                capture={"job_id": "$.job_id"},
            ),
            KafkaEventCheck(
                id="job",
                after="accept",
                event="job",
                key="${job_id}",
                match={"data.job_id": "${job_id}"},
                timeout_s=14,
            ),
        ],
    )
    plan = Plan(
        service_name="consumer-only",
        spec_digest=spec.spec_digest,
        operations=[PlannedOperation(method="POST", path="/submit", use_case="submit_job")],
        events=[
            PlannedEvent(
                name="job", role="consumed", topic="consumer-only.jobs.v1", handler="handle_job"
            )
        ],
    )
    workspace = render_workspace(
        spec=spec,
        plan=plan,
        manifest=load_template_manifest(),
        run_dir=tmp_path / "consumer-only-run",
        redactor=Redactor(),
    ).workspace_root
    use_cases = workspace / "src" / "consumer_only" / "application" / "use_cases"
    use_cases.mkdir(parents=True, exist_ok=True)
    (use_cases / "__init__.py").write_text("", encoding="utf-8")
    submit = use_cases / "submit_job"
    submit.mkdir()
    (submit / "__init__.py").write_text("", encoding="utf-8")
    (submit / "handler.py").write_text(
        "from __future__ import annotations\n\n"
        "from uuid import uuid4\n\n"
        "from consumer_only.application.contracts import (\n"
        "    EventPublisher,\n"
        "    JobData,\n"
        "    SubmitJobCommand,\n"
        "    SubmitJobResult,\n"
        ")\n\n\n"
        "class SubmitJobHandler:\n"
        "    def __init__(self, publisher: EventPublisher) -> None:\n"
        "        self._publisher = publisher\n\n"
        "    def handle(self, command: SubmitJobCommand) -> SubmitJobResult:\n"
        "        job_id = str(uuid4())\n"
        "        self._publisher.publish_job(\n"
        "            JobData(job_id=job_id, value=command.value), key=job_id\n"
        "        )\n"
        '        return SubmitJobResult(job_id=job_id, status="accepted")\n',
        encoding="utf-8",
    )
    source = (workspace / RUNTIME_TEST_REL).read_text(encoding="utf-8")
    assert 'PRIMARY_EVENT_NAME = "job"' in source
    compile(source, RUNTIME_TEST_REL, "exec")
    contract_source = (workspace / "tests" / "integration" / "test_contract.py").read_text(
        encoding="utf-8"
    )
    assert "test_consumer_kafka_event_contract_schema" not in contract_source
    assert "CONSUMER_RESULT_EVENT_TYPE: str | None = None" in contract_source
    compile(contract_source, "test_contract.py", "exec")
    result = _run_pytest(workspace, RUNTIME_TEST_REL)
    assert result.returncode == 0, result.stdout + result.stderr


def test_env_example_is_usable_and_private_env_is_ignored_by_docker(
    pingpong_workspace: Path,
) -> None:
    dockerignore = (pingpong_workspace / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in dockerignore
    assert ".env.*" in dockerignore
    assert "!.env.example" in dockerignore
    env_example = (pingpong_workspace / ".env.example").read_text(encoding="utf-8")
    assert "PINGPONG_API_PORT=8000" in env_example
    assert "KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092" in env_example


def test_generated_operability_docs_cover_kubernetes_inputs(
    pingpong_workspace: Path,
) -> None:
    readme = (pingpong_workspace / "README.md").read_text(encoding="utf-8")
    assert "kafka-connection" in readme
    assert "factory/pingpong:placeholder" in readme
    assert "KAFKA_BOOTSTRAP_SERVERS" in readme
    assert "readiness probe" in readme


def test_generated_contract_test_reads_dod_fixture_and_declared_timeout(
    pingpong_workspace: Path,
) -> None:
    source = (pingpong_workspace / "tests" / "integration" / "test_contract.py").read_text(
        encoding="utf-8"
    )
    assert "dod_checks.json" in source
    assert "timeout_s=timeout_s" in source
    assert '"timeout_s": 30' not in source


def test_generated_openapi_escapes_json_special_characters(tmp_path: Path) -> None:
    summary = 'say "hello" with a \\ slash\nand newline'
    description = 'response "quoted" \\ path\nline'
    request_schema = {
        "type": "object",
        "required": ["digits"],
        "additionalProperties": False,
        "properties": {"digits": {"type": "string", "pattern": r"^\d+$"}},
    }
    spec = NormalizedSpec(
        service_name="escaped",
        purpose="Exercises JSON literal escaping.",
        requires=["http_api"],
        api=[
            ApiOperation(
                method="POST",
                path="/escape",
                operation_id="escape",
                summary=summary,
                request_schema=request_schema,
                responses=[
                    ApiResponse(
                        status_code=200,
                        description=description,
                        content_type="application/json",
                        body_schema={"type": "object"},
                    )
                ],
            )
        ],
        events=[],
        dod=[
            HttpSmokeCheck(
                id="escape",
                method="POST",
                path="/escape",
                request_body={"digits": "123"},
                expect_status=200,
            )
        ],
    )
    plan = Plan(
        service_name="escaped",
        spec_digest=spec.spec_digest,
        operations=[PlannedOperation(method="POST", path="/escape", use_case="escape")],
        events=[],
    )
    workspace = render_workspace(
        spec=spec,
        plan=plan,
        manifest=load_template_manifest(),
        run_dir=tmp_path / "escaped-run",
        redactor=Redactor(),
    ).workspace_root
    module = runpy.run_path(str(workspace / "src" / "escaped" / "infrastructure" / "openapi.py"))
    operation = module["OPENAPI_CONTRACT"]["paths"]["/escape"]["post"]
    assert operation["summary"] == summary
    assert operation["responses"]["200"]["description"] == description
    assert operation["requestBody"]["content"]["application/json"]["schema"] == request_schema


@pytest.mark.parametrize("spec_key", ["pingpong", "echo-chain"])
def test_generated_openapi_contract_matches_the_source_spec(spec_key: str, tmp_path: Path) -> None:
    workspace = _render(spec_key, tmp_path)
    module = runpy.run_path(
        str(workspace / "src" / spec_key.replace("-", "_") / "infrastructure" / "openapi.py")
    )
    contract: dict[str, Any] = module["OPENAPI_CONTRACT"]
    raw = yaml.safe_load(
        (SPEC_FIXTURES[spec_key][0] / "contracts" / "openapi.yaml").read_text(encoding="utf-8")
    )
    assert contract["openapi"] == raw["openapi"]
    assert set(contract["paths"]) == set(raw["paths"])
    for path, path_item in raw["paths"].items():
        for method, operation in path_item.items():
            generated = contract["paths"][path][method]
            assert generated["operationId"] == operation["operationId"]
            assert generated["summary"] == operation["summary"]
            assert set(generated["responses"]) == set(operation["responses"])
            for status, response in operation["responses"].items():
                generated_response = generated["responses"][status]
                assert generated_response["description"] == response["description"]
                raw_content = response.get("content", {})
                generated_content = generated_response.get("content", {})
                assert set(generated_content) == set(raw_content)
                for media_type, media in raw_content.items():
                    assert generated_content[media_type]["schema"] == media["schema"]
            raw_schema = operation["requestBody"]["content"]["application/json"]["schema"]
            assert generated["requestBody"]["content"]["application/json"]["schema"] == raw_schema
