from __future__ import annotations

import importlib
import importlib.util
import json
import os
import runpy
import subprocess
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import yaml
from factory_harness.redaction import Redactor
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.planner.models import Plan
from service_factory.render import render_workspace
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import NormalizedSpec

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
VALID_UUID = "11111111-1111-4111-8111-111111111111"
VALID_TIMESTAMP = "2026-12-27T10:00:00Z"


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
    plan = Plan.model_validate(
        json.loads(planner_fixture.read_text(encoding="utf-8"))["structured"]["plan"]
    )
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


def _mutate_text(relative: str, old: str, new: str) -> Callable[[Path], None]:
    def mutate(workspace: Path) -> None:
        target = workspace / relative
        source = target.read_text(encoding="utf-8")
        assert old in source, f"{old!r} not found in {relative}"
        updated = source.replace(old, new, 1)
        assert updated != source
        target.write_text(updated, encoding="utf-8")

    return mutate


def _clear_package_modules(package: str) -> None:
    for name in list(sys.modules):
        if name == package or name.startswith(f"{package}."):
            sys.modules.pop(name, None)


@contextmanager
def _load_contract_module(workspace: Path, package: str) -> Generator[Any]:
    previous_path = list(sys.path)
    _clear_package_modules(package)
    sys.path.insert(0, str(workspace / "src"))
    module_name = f"_rendered_m02_contract_{package}_{uuid4().hex}"
    module_path = workspace / "tests" / "integration" / "test_contract.py"
    try:
        importlib.invalidate_caches()
        spec = importlib.util.spec_from_file_location(module_name, module_path)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(module_name, None)
        _clear_package_modules(package)
        sys.path[:] = previous_path
        importlib.invalidate_caches()


@pytest.mark.parametrize("spec_key", ["pingpong", "echo-chain"])
def test_generated_m02_runtime_contract_tests_pass(spec_key: str, tmp_path: Path) -> None:
    workspace = _render(spec_key, tmp_path)
    result = _run_pytest(workspace, RUNTIME_TEST_REL)
    assert result.returncode == 0, result.stdout + result.stderr


_KAFKA_REL = "src/pingpong/adapters/outbound/kafka.py"
_APP_REL = "src/pingpong/bootstrap/app.py"
_HTTP_REL = "src/pingpong/adapters/inbound/http.py"
_LOGGING_REL = "src/pingpong/infrastructure/logging.py"

M02_MUTATIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "publish-gate-bypassed",
        _HTTP_REL,
        "        result = await gate.run(handler_publish_pong.handle, command)\n",
        "        result = handler_publish_pong.handle(command)\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_http_liveness_metrics_and_overload_are_bounded_under_publish_load",
    ),
    (
        "poller-failure-unsupervised",
        _KAFKA_REL,
        "            except Exception:\n"
        '                logger.error("kafka_poller_failed")\n'
        "                self._poller_failed.set()\n"
        "                self._fail_pending()\n"
        "                return\n",
        "            except Exception:\n                return\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_kafka_poller_failure_fails_pending_readiness_and_new_publishes",
    ),
    (
        "request-body-limit-disabled",
        _APP_REL,
        "        self.max_bytes = max_bytes\n",
        "        self.max_bytes = 10**9\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_http_request_size_enforced_before_parsing_including_chunked_and_bad_length",
    ),
    (
        "readiness-topic-lookup-side-effect",
        _KAFKA_REL,
        "            topic_metadata = topics.get(topic)\n"
        "            if topic_metadata is None or "
        'getattr(topic_metadata, "error", None) is not None:\n'
        '                raise RuntimeError("event broker unavailable")\n',
        "            topic_metadata = topics.get(topic)\n"
        "            if topic_metadata is None:\n"
        "                scoped = self._metadata_client().list_topics(\n"
        "                    topic=topic, timeout=remaining\n"
        "                )\n"
        "                topics.update(scoped.topics)\n"
        "                topic_metadata = topics.get(topic)\n"
        "            if (\n"
        "                topic_metadata is None\n"
        '                or getattr(topic_metadata, "error", None) is not None\n'
        "            ):\n"
        '                raise RuntimeError("event broker unavailable")\n',
        "tests/integration/test_runtime_surfaces.py::"
        "test_ready_uses_one_bounded_metadata_call_without_topic_lookup",
    ),
    (
        "readiness-timeout-budget-removed",
        _APP_REL,
        "            await asyncio.wait_for(\n"
        "                asyncio.shield(future),\n"
        "                timeout=resolved_settings.readiness_timeout_seconds,\n"
        "            )\n",
        "            await asyncio.shield(future)\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_readiness_timeout_is_bounded_and_liveness_stays_responsive",
    ),
    (
        "late-ack-metric-not-counted",
        _KAFKA_REL,
        "            if err is None:\n"
        "                record_event_produced(topic=topic, event=event_type)\n",
        "            if False and err is None:\n"
        "                record_event_produced(topic=topic, event=event_type)\n",
        "tests/integration/test_runtime_surfaces.py::"
        "test_kafka_publish_counts_late_acknowledgement_in_callback",
    ),
    (
        "publish-failure-log-correlation-dropped",
        _APP_REL,
        "        logger.warning(\n"
        '            "event_publish_failed",\n'
        "            path=request.url.path,\n"
        "            reason=reason,\n"
        "            trace_id=trace_id,\n"
        "        )\n",
        '        logger.warning("event_publish_failed", path=request.url.path)\n',
        "tests/integration/test_runtime_surfaces.py::"
        "test_http_publish_failure_reason_metric_and_trace_id",
    ),
    (
        "logging-endpoint-redaction-disabled",
        _LOGGING_REL,
        '    return _HOST_PORT_RE.sub("<redacted-endpoint>", redacted)\n',
        "    return text\n",
        "tests/integration/test_runtime_surfaces.py::test_logging_redacts_broker_endpoints",
    ),
    (
        "logging-filter-installation-removed",
        _LOGGING_REL,
        "    for handler in logging.getLogger().handlers:\n"
        "        handler.setFormatter(formatter)\n"
        "        handler.addFilter(redaction_filter)\n",
        "    for handler in logging.getLogger().handlers:\n        pass\n",
        "tests/integration/test_runtime_surfaces.py::test_logging_redacts_broker_endpoints",
    ),
)


@pytest.mark.parametrize(
    ("mutation", "relative", "old", "new", "node"),
    M02_MUTATIONS,
    ids=[row[0] for row in M02_MUTATIONS],
)
def test_generated_m02_targeted_mutations_are_detected(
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


def _assert_openapi_metadata_matches_source(workspace: Path, spec_key: str) -> None:
    module = runpy.run_path(
        str(workspace / "src" / spec_key.replace("-", "_") / "infrastructure" / "openapi.py")
    )
    contract = module["OPENAPI_CONTRACT"]
    raw = yaml.safe_load(
        (SPEC_FIXTURES[spec_key][0] / "contracts" / "openapi.yaml").read_text(encoding="utf-8")
    )
    assert contract["info"] == raw["info"]


@pytest.mark.parametrize("spec_key", ["pingpong", "echo-chain"])
def test_generated_openapi_metadata_matches_source_contract(spec_key: str, tmp_path: Path) -> None:
    _assert_openapi_metadata_matches_source(_render(spec_key, tmp_path), spec_key)


@pytest.mark.parametrize(
    ("spec_key", "old", "new"),
    [
        ("pingpong", '"title": "PingPong"', '"title": "pingpong API"'),
        ("echo-chain", '"title": "EchoChain"', '"title": "echo-chain API"'),
    ],
)
def test_openapi_metadata_drift_mutation_is_detected(
    spec_key: str, old: str, new: str, tmp_path: Path
) -> None:
    workspace = _render(
        spec_key,
        tmp_path,
        mutate=_mutate_text(
            f"src/{spec_key.replace('-', '_')}/infrastructure/openapi.py", old, new
        ),
    )
    with pytest.raises(AssertionError):
        _assert_openapi_metadata_matches_source(workspace, spec_key)


def _assert_compose_hardening(compose: str) -> None:
    assert 'KAFKA_AUTO_CREATE_TOPICS_ENABLE: "false"' in compose
    assert "--bootstrap-server kafka:19092" in compose
    assert "--bootstrap-server localhost:9092" not in compose
    parsed = yaml.safe_load(compose)
    assert isinstance(parsed, dict)
    services = parsed["services"]
    assert services["api"]["depends_on"]["kafka-init"]["condition"] == (
        "service_completed_successfully"
    )
    kafka = services["kafka"]
    assert kafka["environment"]["KAFKA_AUTO_CREATE_TOPICS_ENABLE"] == "false"
    healthcheck = " ".join(kafka["healthcheck"]["test"])
    assert "--bootstrap-server kafka:19092" in healthcheck
    assert "localhost:9092" not in healthcheck
    init = services["kafka-init"]
    init_command = " ".join(init["command"])
    assert "kafka-topics.sh" in init_command
    assert "kafka:19092" in init_command
    if "consumer" in services:
        assert services["consumer"]["depends_on"]["kafka-init"]["condition"] == (
            "service_completed_successfully"
        )


def test_compose_healthcheck_and_topic_provisioning(tmp_path: Path) -> None:
    for spec_key in ("pingpong", "echo-chain"):
        workspace = _render(spec_key, tmp_path / spec_key)
        compose = (workspace / "compose.yaml").read_text(encoding="utf-8")
        _assert_compose_hardening(compose)
        validated = run_deterministic_validation(
            SPEC_FIXTURES[spec_key][0], load_template_manifest()
        )
        assert validated.spec is not None
        for event in validated.spec.events:
            if event.name in {"pong", "echo.requested", "echo.completed"}:
                assert event.topic in compose


def test_compose_healthcheck_mutation_is_detected(tmp_path: Path) -> None:
    workspace = _render(
        "pingpong",
        tmp_path,
        mutate=_mutate_text(
            "compose.yaml",
            "--bootstrap-server kafka:19092 >/dev/null",
            "--bootstrap-server localhost:9092 >/dev/null",
        ),
    )
    compose = (workspace / "compose.yaml").read_text(encoding="utf-8")
    with pytest.raises(AssertionError):
        _assert_compose_hardening(compose)


def test_compose_auto_create_and_init_mutations_are_detected(tmp_path: Path) -> None:
    auto_create = _render(
        "pingpong",
        tmp_path / "auto",
        mutate=_mutate_text(
            "compose.yaml",
            'KAFKA_AUTO_CREATE_TOPICS_ENABLE: "false"',
            'KAFKA_AUTO_CREATE_TOPICS_ENABLE: "true"',
        ),
    )
    with pytest.raises(AssertionError):
        _assert_compose_hardening((auto_create / "compose.yaml").read_text(encoding="utf-8"))
    init_missing = _render(
        "pingpong",
        tmp_path / "init",
        mutate=_mutate_text(
            "compose.yaml",
            "condition: service_completed_successfully",
            "condition: service_started",
        ),
    )
    with pytest.raises(AssertionError):
        _assert_compose_hardening((init_missing / "compose.yaml").read_text(encoding="utf-8"))


def test_generated_request_body_limit_has_escaped_field_headroom(tmp_path: Path) -> None:
    workspace = _render("pingpong", tmp_path)
    settings = (workspace / "src/pingpong/infrastructure/settings.py").read_text(encoding="utf-8")
    assert "max_request_body_bytes: int = Field(default=" in settings
    limit = int(
        settings.split("max_request_body_bytes: int = Field(default=", 1)[1].split(",", 1)[0]
    )
    assert limit >= 256 * 12
    assert limit < 100_000


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now


def _pingpong_envelope(module: Any, event_id: str | None = None) -> dict[str, Any]:
    return {
        "event_id": event_id or str(uuid4()),
        "event_type": "pong",
        "schema_version": 1,
        "source": "pingpong",
        "occurred_at": VALID_TIMESTAMP,
        "data": {
            "ping_id": VALID_UUID,
            "message": f"ping {module.SMOKE_MARKER}",
            "ponged_at": VALID_TIMESTAMP,
        },
    }


def _fake_message(
    envelope: dict[str, Any],
    *,
    key: str = VALID_UUID,
    offset: int = 11,
    topic: str = "pingpong.pongs.v1",
) -> Any:
    return SimpleNamespace(
        topic=topic,
        partition=0,
        offset=offset,
        key=key,
        value=json.dumps(envelope).encode("utf-8"),
    )


def _run_generated_verifier(
    module: Any,
    scheduled: list[tuple[float, Any]],
    *,
    window: float = 0.05,
) -> list[dict[str, Any]]:
    clock = _FakeClock()
    pending = list(scheduled)

    class FakeConsumer:
        def __init__(self, *, bootstrap_servers: str, group_id: str, topics: list[str]) -> None:
            del bootstrap_servers, group_id, topics

        def start(self, start_offsets: Any = None) -> None:
            del start_offsets

        def poll(self, timeout: float | None = None) -> Any:
            assert timeout is not None
            until = clock.now + timeout
            for index, (due, _message) in enumerate(pending):
                if due <= until:
                    clock.now = max(clock.now, due)
                    return pending.pop(index)[1]
            clock.now = until
            return None

        def close(self) -> None:
            return None

    module.time = SimpleNamespace(monotonic=clock.monotonic)
    module.OBSERVATION_WINDOW_SECONDS = window
    module.KafkaEventConsumer = FakeConsumer
    captures = {"ping_id": VALID_UUID}
    correlations = module._event_correlations("pong", captures)
    return module._consume_event_groups(
        "unused",
        "pong",
        captures,
        {"pingpong.pongs.v1": {0: 10}},
        correlations,
    )


def test_contract_verifier_rejects_duplicates_wrong_key_wrong_topic_and_delayed_duplicate(
    tmp_path: Path,
) -> None:
    workspace = _render("pingpong", tmp_path)
    with _load_contract_module(workspace, "pingpong") as module:
        envelope = _pingpong_envelope(module)
        records = _run_generated_verifier(
            module,
            [(100.0, _fake_message(envelope))],
            window=0.05,
        )
        assert len(records) == 1

        with pytest.raises(AssertionError, match="exactly one|event not observed|missing offset"):
            _run_generated_verifier(
                module,
                [
                    (100.0, _fake_message(envelope, offset=11)),
                    (100.01, _fake_message(envelope, offset=12)),
                ],
                window=0.05,
            )

        with pytest.raises(AssertionError, match="event not observed"):
            _run_generated_verifier(
                module,
                [(100.0, _fake_message(envelope, key="wrong-key"))],
                window=0.05,
            )

        with pytest.raises(AssertionError, match="missing offset boundary|event not observed"):
            _run_generated_verifier(
                module,
                [(100.0, _fake_message(envelope, topic="wrong.topic"))],
                window=0.05,
            )

        with pytest.raises(AssertionError, match="exactly one"):
            _run_generated_verifier(
                module,
                [
                    (100.0, _fake_message(envelope, offset=11)),
                    (100.5, _fake_message(envelope, offset=12)),
                ],
                window=1.0,
            )

        outside_window = _run_generated_verifier(
            module,
            [
                (100.0, _fake_message(envelope, offset=11)),
                (100.5, _fake_message(envelope, offset=12)),
            ],
            window=0.05,
        )
        assert len(outside_window) == 1


def test_contract_verifier_count_check_mutation_is_detected(tmp_path: Path) -> None:
    workspace = _render(
        "pingpong",
        tmp_path,
        mutate=_mutate_text(
            "tests/integration/test_contract.py",
            "assert len(group_envelopes) == 1, (",
            "assert len(group_envelopes) >= 1, (",
        ),
    )
    with _load_contract_module(workspace, "pingpong") as module:
        envelope = _pingpong_envelope(module)
        result = _run_generated_verifier(
            module,
            [
                (100.0, _fake_message(envelope, offset=11)),
                (100.01, _fake_message(envelope, offset=12)),
            ],
            window=0.05,
        )
        assert len(result) == 1


def test_generated_readiness_and_request_limit_surfaces_cover_multi_topic(tmp_path: Path) -> None:
    workspace = _render("echo-chain", tmp_path)
    kafka = (workspace / "src" / "echo_chain" / "adapters" / "outbound" / "kafka.py").read_text(
        encoding="utf-8"
    )
    assert "for topic in OUTPUT_TOPICS:" in kafka
    assert "list_topics(topic=" not in kafka
    assert '"echo-chain.requests.v1"' in kafka
    assert '"echo-chain.results.v1"' in kafka
    runtime = (workspace / RUNTIME_TEST_REL).read_text(encoding="utf-8")
    assert "test_ready_uses_one_bounded_metadata_call_without_topic_lookup" in runtime
    assert (
        "test_http_request_size_enforced_before_parsing_including_chunked_and_bad_length" in runtime
    )
    assert "test_kafka_poller_failure_fails_pending_readiness_and_new_publishes" in runtime
    assert "test_readiness_timeout_is_bounded_and_liveness_stays_responsive" in runtime


def test_m02_contract_test_verifier_source_has_observation_window_and_count_assertion(
    tmp_path: Path,
) -> None:
    workspace = _render("pingpong", tmp_path)
    source = (workspace / "tests" / "integration" / "test_contract.py").read_text(encoding="utf-8")
    assert "OBSERVATION_WINDOW_SECONDS = 1.5" in source
    assert "def _consume_all_matching(" in source
    assert "_consume_matching(" not in source
    assert "expected exactly one correlated" in source
    assert "observation window" in source


def test_contract_verifier_premature_success_mutation_is_detected(tmp_path: Path) -> None:
    workspace = _render(
        "pingpong",
        tmp_path,
        mutate=_mutate_text(
            "tests/integration/test_contract.py",
            "            if duplicate_deadline is None:\n"
            "                duplicate_deadline = time.monotonic() + window\n",
            "            return records\n",
        ),
    )
    with _load_contract_module(workspace, "pingpong") as module:
        envelope = _pingpong_envelope(module)
        result = _run_generated_verifier(
            module,
            [
                (100.0, _fake_message(envelope, offset=11)),
                (100.01, _fake_message(envelope, offset=12)),
            ],
            window=0.05,
        )
        assert len(result) == 1


def _run_broker_contract_test(
    workspace: Path,
    kafka_bootstrap: str,
    *,
    node: str = "tests/integration/test_contract.py::test_http_kafka_event_contract_schema",
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(workspace / "src")
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["KAFKA_BOOTSTRAP_SERVERS"] = kafka_bootstrap
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            node,
            "-p",
            "no:cacheprovider",
        ],
        cwd=workspace,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _duplicate_produce_mutation(workspace: Path) -> None:
    target = workspace / _KAFKA_REL
    source = target.read_text(encoding="utf-8")
    old = (
        "            self._producer.produce(\n"
        "                topic=topic,\n"
        '                key=key.encode("utf-8"),\n'
        "                value=payload,\n"
        "                on_delivery=on_delivery,\n"
        "            )\n"
    )
    assert old in source
    target.write_text(source.replace(old, old + old, 1), encoding="utf-8")


def _delayed_duplicate_mutation(workspace: Path) -> None:
    target = workspace / _KAFKA_REL
    source = target.read_text(encoding="utf-8")
    old = (
        '            reason = "publisher_failed" if self._poller_failed.is_set() '
        'else "delivery_error"\n'
        '            raise EventPublishError("event publish failed", reason=reason)\n'
        "\n"
        "    def ping"
    )
    new = (
        '            reason = "publisher_failed" if self._poller_failed.is_set() '
        'else "delivery_error"\n'
        '            raise EventPublishError("event publish failed", reason=reason)\n'
        "\n"
        "        def _delayed_duplicate() -> None:\n"
        "            time.sleep(0.3)\n"
        "            self._producer.produce(\n"
        "                topic=topic,\n"
        '                key=key.encode("utf-8"),\n'
        "                value=payload,\n"
        "                on_delivery=on_delivery,\n"
        "            )\n"
        "\n"
        "        threading.Thread(target=_delayed_duplicate, daemon=True).start()\n"
        "\n"
        "    def ping"
    )
    assert old in source
    target.write_text(source.replace(old, new, 1), encoding="utf-8")


@pytest.mark.docker
def test_real_broker_exactly_one_verifier_and_targeted_mutations(
    kafka_bootstrap: str, tmp_path: Path
) -> None:
    baseline = _render("pingpong", tmp_path / "baseline")
    result = _run_broker_contract_test(baseline, kafka_bootstrap)
    assert result.returncode == 0, result.stdout + result.stderr

    echo_baseline = _render("echo-chain", tmp_path / "echo-baseline")
    result = _run_broker_contract_test(
        echo_baseline,
        kafka_bootstrap,
        node="tests/integration/test_contract.py::test_consumer_kafka_event_contract_schema",
    )
    assert result.returncode == 0, result.stdout + result.stderr

    duplicate = _render("pingpong", tmp_path / "duplicate", mutate=_duplicate_produce_mutation)
    result = _run_broker_contract_test(duplicate, kafka_bootstrap)
    assert result.returncode == 1, result.stdout + result.stderr

    wrong_key = _render(
        "pingpong",
        tmp_path / "wrong-key",
        mutate=_mutate_text(
            _KAFKA_REL,
            '                key=key.encode("utf-8"),',
            '                key=b"wrong-correlation-key",',
        ),
    )
    result = _run_broker_contract_test(wrong_key, kafka_bootstrap)
    assert result.returncode == 1, result.stdout + result.stderr

    wrong_topic = _render(
        "pingpong",
        tmp_path / "wrong-topic",
        mutate=_mutate_text(
            _KAFKA_REL,
            "        topic = EVENT_TOPICS[event_type]\n",
            '        topic = "pingpong.wrong-topic.v1"\n',
        ),
    )
    result = _run_broker_contract_test(wrong_topic, kafka_bootstrap)
    assert result.returncode == 1, result.stdout + result.stderr

    delayed = _render("pingpong", tmp_path / "delayed", mutate=_delayed_duplicate_mutation)
    result = _run_broker_contract_test(delayed, kafka_bootstrap)
    assert result.returncode == 1, result.stdout + result.stderr

    premature = _render(
        "pingpong",
        tmp_path / "premature",
        mutate=_duplicate_produce_mutation,
    )
    contract_path = premature / "tests" / "integration" / "test_contract.py"
    contract_source = contract_path.read_text(encoding="utf-8")
    marker = (
        "            if duplicate_deadline is None:\n"
        "                duplicate_deadline = time.monotonic() + window\n"
    )
    assert marker in contract_source
    contract_path.write_text(
        contract_source.replace(marker, "            return records\n", 1),
        encoding="utf-8",
    )
    result = _run_broker_contract_test(premature, kafka_bootstrap)
    assert result.returncode == 0, result.stdout + result.stderr


def test_repair_prompt_gate_normalization_scrubs_memory_addresses_and_trace_ids() -> None:
    from service_factory.pipeline.build import _normalize_prompt_gate_line

    line = (
        '{"trace_id": "8bd4d02ef9c44fcfb0b4dba7205c31d2", '
        "client=<httpx.AsyncClient object at 0x7f8453cac140>, "
        'timestamp": "2026-12-28T20:15:09.634967Z"} 7.32s'
    )
    normalized = _normalize_prompt_gate_line(line)
    assert "0x7f8453cac140" not in normalized
    assert "8bd4d02ef9c44fcfb0b4dba7205c31d2" not in normalized
    assert "20:15:09" not in normalized
    assert "7.32s" not in normalized
    assert "<address>" in normalized and "<id>" in normalized and "<timestamp>" in normalized
