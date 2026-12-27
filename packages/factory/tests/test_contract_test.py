from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import shutil
import sys
from collections.abc import Generator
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
SPEC_FIXTURES = {
    "pingpong": (
        REPO_ROOT / "specs" / "pingpong",
        REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json",
    ),
    "echo-chain": (
        REPO_ROOT / "specs" / "echo-chain",
        REPO_ROOT / "fixtures" / "scripted" / "echo-chain" / "planner" / "1.json",
    ),
}
VALID_UUID = "11111111-1111-4111-8111-111111111111"
VALID_TIMESTAMP = "2026-12-27T10:00:00Z"


def _render_workspace(spec_key: str, tmp_path: Path) -> Any:
    spec_dir, planner_fixture = SPEC_FIXTURES[spec_key]
    manifest = load_template_manifest()
    validated = run_deterministic_validation(spec_dir, manifest)
    assert validated.spec is not None, validated.errors
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    plan_payload = json.loads(planner_fixture.read_text(encoding="utf-8"))["structured"]["plan"]
    plan = Plan.model_validate(plan_payload)
    return render_workspace(
        spec=spec,
        plan=plan,
        manifest=manifest,
        run_dir=tmp_path / f"{spec_key}-run",
        redactor=Redactor(),
    )


def _apply_scripted_builder(workspace: Path, scenario: str) -> None:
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


def _clear_package_modules(package: str) -> None:
    for name in list(sys.modules):
        if name == package or name.startswith(f"{package}."):
            sys.modules.pop(name, None)


@contextmanager
def _load_contract_module(workspace: Path, package: str) -> Generator[Any]:
    previous_path = list(sys.path)
    _clear_package_modules(package)
    sys.path.insert(0, str(workspace / "src"))
    module_name = f"_rendered_contract_{package}_{uuid4().hex}"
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


@pytest.fixture(scope="module")
def pingpong_workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    workspace = _render_workspace(
        "pingpong", tmp_path_factory.mktemp("pingpong-contract")
    ).workspace_root
    _apply_scripted_builder(workspace, "default")
    return workspace


@pytest.fixture(scope="module")
def echo_chain_workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    workspace = _render_workspace(
        "echo-chain", tmp_path_factory.mktemp("echo-chain-contract")
    ).workspace_root
    _apply_scripted_builder(workspace, "echo-chain")
    return workspace


def _pingpong_envelope() -> dict[str, Any]:
    return {
        "event_id": VALID_UUID,
        "event_type": "pong",
        "schema_version": 1,
        "source": "pingpong",
        "occurred_at": VALID_TIMESTAMP,
        "data": {
            "ping_id": VALID_UUID,
            "message": "ping sf-integration-marker",
            "ponged_at": VALID_TIMESTAMP,
        },
    }


def _pingpong_record(
    envelope: dict[str, Any],
    *,
    topic: str = "pingpong.pongs.v1",
    key: str = VALID_UUID,
) -> dict[str, Any]:
    return {"topic": topic, "key": key, "envelope": envelope}


def _fake_kafka_message(
    envelope: dict[str, Any],
    *,
    offset: int,
    key: str = VALID_UUID,
    topic: str = "pingpong.pongs.v1",
    partition: int = 0,
) -> Any:
    return SimpleNamespace(
        topic=topic,
        partition=partition,
        offset=offset,
        key=key,
        value=json.dumps(envelope).encode("utf-8"),
    )


@pytest.mark.parametrize(
    ("spec_key", "scenario", "expected_topic", "expected_event_type"),
    [
        ("pingpong", "default", "pingpong.pongs.v1", "pong"),
        ("echo-chain", "echo-chain", "echo-chain.requests.v1", "echo.requested"),
    ],
)
def test_rendered_contract_test_uses_spec_contracts_not_generated_adapter(
    spec_key: str,
    scenario: str,
    expected_topic: str,
    expected_event_type: str,
    tmp_path: Path,
) -> None:
    rendered = _render_workspace(spec_key, tmp_path)
    workspace = rendered.workspace_root
    _apply_scripted_builder(workspace, scenario)
    source = (workspace / "tests" / "integration" / "test_contract.py").read_text(encoding="utf-8")
    assert expected_topic in source
    assert expected_event_type in source
    compile(source, "test_contract.py", "exec")
    assert "EVENT_SCHEMAS" not in source
    assert "EVENT_TOPICS" not in source
    assert "from jsonschema import" in source
    assert "FormatChecker" in source
    assert "date-time" in source
    if spec_key == "pingpong":
        assert "def test_http_publish_failure_returns_problem" in source
    if spec_key == "echo-chain":
        assert "def test_consumer_kafka_event_contract_schema" in source


def test_rendered_contract_helpers_accept_valid_and_reject_each_violation(
    pingpong_workspace: Path,
) -> None:
    with _load_contract_module(pingpong_workspace, "pingpong") as module:
        assert module.EVENT_KEY_CAPTURE == "ping_id"
        assert module.PUBLISH_FAILURE_CONTENT_TYPE == "application/problem+json"
        assert module._check_date_time("2026-12-27T10:00:00+01:00") is True
        assert module._check_date_time("2026-12-27T10:00:00.250Z") is True
        assert module._check_date_time("2026-12-27T10:00:00z") is True
        assert module._check_date_time("2026-12-27t10:00:00z") is True
        assert module._check_date_time("2026-12-27T10:00:00+00:60") is False
        assert module._check_date_time("2026-12-27T10:00:00+24:00") is False

        valid_response = {"ping_id": VALID_UUID, "status": "accepted"}
        valid_problem_422 = {
            "type": "urn:problem:validation_error",
            "title": "Request validation failed",
            "status": 422,
            "detail": "The request is invalid.",
        }
        valid_problem_503 = {
            "type": "urn:problem:event_publish_failed",
            "title": "Event publish failed",
            "status": 503,
            "detail": "The event could not be published.",
        }
        valid_envelope = _pingpong_envelope()
        valid_record = _pingpong_record(valid_envelope)
        captures = {"ping_id": VALID_UUID}

        module._assert_http_response_contract(202, "application/json", valid_response)
        module._assert_http_response_contract(
            202, "application/json; charset=utf-8", valid_response
        )
        module._assert_problem_response_contract(
            422,
            "application/problem+json",
            valid_problem_422,
            expected_status=module.ERROR_EXPECT_STATUS,
            content_type_prefix=module.ERROR_CONTENT_TYPE,
            schema=module.ERROR_RESPONSE_SCHEMA,
            label="invalid request",
        )
        module._assert_problem_response_contract(
            503,
            "application/problem+json",
            valid_problem_503,
            expected_status=module.PUBLISH_FAILURE_EXPECT_STATUS,
            content_type_prefix=module.ERROR_CONTENT_TYPE,
            schema=module.PUBLISH_FAILURE_RESPONSE_SCHEMA,
            label="publish failure",
        )
        module._assert_problem_response_contract(
            422,
            "application/problem+json",
            valid_problem_422,
            expected_status=422,
            content_type_prefix="application/problem+json",
            schema=None,
            label="fallback problem",
        )
        assert module._assert_kafka_dod_match(valid_envelope, captures) is True
        assert (
            module._assert_event_record_contract(
                valid_record, "pong", captures, require_dod_match=True
            )
            == valid_envelope
        )
        lowercase_envelope = {**valid_envelope, "occurred_at": "2026-12-27T10:00:00z"}
        assert (
            module._assert_event_record_contract(
                _pingpong_record(lowercase_envelope),
                "pong",
                captures,
                require_dod_match=True,
            )
            == lowercase_envelope
        )
        assert module._assert_kafka_dod_match({"event_type": "unrelated"}, captures) is False

        def _expect_http_failure(status_code: int, content_type: str | None, data: Any) -> None:
            with pytest.raises(AssertionError):
                module._assert_http_response_contract(status_code, content_type, data)

        _expect_http_failure(200, "application/json", valid_response)
        _expect_http_failure(202, "text/plain", valid_response)
        _expect_http_failure(202, "application/json", {**valid_response, "ping_id": "not-a-uuid"})
        _expect_http_failure(202, "application/json", {**valid_response, "extra": "field"})
        _expect_http_failure(202, "application/json", {"ping_id": VALID_UUID})
        _expect_http_failure(202, "application/json", {**valid_response, "status": "rejected"})

        def _expect_problem_failure(
            status_code: int,
            content_type: str | None,
            data: Any,
            *,
            expected_status: int,
            schema: dict[str, Any] | None,
        ) -> None:
            with pytest.raises(AssertionError):
                module._assert_problem_response_contract(
                    status_code,
                    content_type,
                    data,
                    expected_status=expected_status,
                    content_type_prefix=module.ERROR_CONTENT_TYPE,
                    schema=schema,
                    label="problem",
                )

        _expect_problem_failure(
            200,
            "application/problem+json",
            valid_problem_422,
            expected_status=422,
            schema=module.ERROR_RESPONSE_SCHEMA,
        )
        _expect_problem_failure(
            422,
            "application/json",
            valid_problem_422,
            expected_status=422,
            schema=module.ERROR_RESPONSE_SCHEMA,
        )
        _expect_problem_failure(
            422,
            "application/problem+json",
            {key: value for key, value in valid_problem_422.items() if key != "detail"},
            expected_status=422,
            schema=module.ERROR_RESPONSE_SCHEMA,
        )
        _expect_problem_failure(
            422,
            "application/problem+json",
            {**valid_problem_422, "status": "422"},
            expected_status=422,
            schema=module.ERROR_RESPONSE_SCHEMA,
        )
        _expect_problem_failure(
            422,
            "application/problem+json",
            {**valid_problem_422, "status": 409},
            expected_status=422,
            schema=module.ERROR_RESPONSE_SCHEMA,
        )
        _expect_problem_failure(
            422,
            "application/problem+json",
            {"type": "urn:problem:validation_error", "title": "t", "status": 422},
            expected_status=422,
            schema=None,
        )

        def _expect_event_failure(
            candidate_record: dict[str, Any],
            *,
            require_dod_match: bool = True,
        ) -> None:
            with pytest.raises(AssertionError):
                module._assert_event_record_contract(
                    candidate_record,
                    "pong",
                    captures,
                    require_dod_match=require_dod_match,
                )

        _expect_event_failure(_pingpong_record(valid_envelope, topic="pingpong.pongs.v2"))
        _expect_event_failure(_pingpong_record({**valid_envelope, "event_type": "not-pong"}))
        _expect_event_failure(_pingpong_record({**valid_envelope, "event_id": "not-a-uuid"}))
        _expect_event_failure(
            _pingpong_record({**valid_envelope, "occurred_at": "2026-12-27T10:00:00"})
        )
        _expect_event_failure(
            _pingpong_record({**valid_envelope, "occurred_at": "not-a-timestamp"})
        )
        for malformed_timestamp in (
            "20261227T100000+00:00",
            "2026-12-27T10:00+00:00",
            "2026-12-27T10:00:00+01:02:03",
            "2026-12-27T10:00:00+00:60",
            "2026-12-27T10:00:00+24:00",
        ):
            assert module._check_date_time(malformed_timestamp) is False
            _expect_event_failure(
                _pingpong_record({**valid_envelope, "occurred_at": malformed_timestamp})
            )
        _expect_event_failure(_pingpong_record({**valid_envelope, "extra": "field"}))
        _expect_event_failure(_pingpong_record({**valid_envelope, "schema_version": 2}))
        _expect_event_failure(
            _pingpong_record(
                {
                    **valid_envelope,
                    "data": {**valid_envelope["data"], "ping_id": "not-a-uuid"},
                }
            )
        )
        _expect_event_failure(
            _pingpong_record(
                {
                    **valid_envelope,
                    "data": {
                        key: value
                        for key, value in valid_envelope["data"].items()
                        if key != "message"
                    },
                }
            )
        )
        _expect_event_failure(_pingpong_record(valid_envelope, key="other-key"))
        dod_mismatch_envelope = {
            **valid_envelope,
            "data": {**valid_envelope["data"], "message": "ping other"},
        }
        _expect_event_failure(_pingpong_record(dod_mismatch_envelope))
        assert (
            module._assert_event_record_contract(
                _pingpong_record(dod_mismatch_envelope),
                "pong",
                captures,
                require_dod_match=False,
            )
            == dod_mismatch_envelope
        )
        with pytest.raises(AssertionError):
            module._assert_event_record_contract(
                valid_record, "unknown", captures, require_dod_match=True
            )


def test_public_http_contract_test_fails_on_violating_record_and_passes_on_valid(
    pingpong_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _load_contract_module(pingpong_workspace, "pingpong") as module:
        valid_response = {"ping_id": VALID_UUID, "status": "accepted"}
        valid_envelope = _pingpong_envelope()
        holder = {"record": _pingpong_record(valid_envelope)}
        calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        call_order: list[str] = []
        boundary = {"pingpong.pongs.v1": {0: 7}}

        def fake_capture_end_offsets(
            bootstrap: str, topics: list[str]
        ) -> dict[str, dict[int, int]]:
            call_order.append("capture")
            assert bootstrap == "unused"
            assert topics == ["pingpong.pongs.v1"]
            return boundary

        def fake_post_smoke(bootstrap: str) -> tuple[dict[str, Any], dict[str, Any]]:
            call_order.append("post")
            return valid_response, {"ping_id": VALID_UUID}

        def fake_consume(*args: Any, **kwargs: Any) -> dict[str, Any]:
            call_order.append("consume")
            calls.append((args, kwargs))
            return holder["record"]

        monkeypatch.setattr(module, "_capture_end_offsets", fake_capture_end_offsets)
        monkeypatch.setattr(module, "_post_smoke", fake_post_smoke)
        monkeypatch.setattr(module, "_consume_matching", fake_consume)

        module.test_http_kafka_event_contract_schema("unused")
        assert call_order == ["capture", "post", "consume"]
        assert len(calls) == 1
        args, kwargs = calls[0]
        assert args[0] == "unused"
        assert args[1] == [module.EVENT_CONTRACTS[module.HTTP_EVENT_TYPE]["topic"]]
        assert kwargs["event_type"] == module.HTTP_EVENT_TYPE
        assert kwargs["min_offsets"] == boundary
        assert "exclude_event_type" not in kwargs

        invalid_records = [
            _pingpong_record(valid_envelope, topic="pingpong.pongs.v2"),
            _pingpong_record(valid_envelope, key="other-key"),
            _pingpong_record({**valid_envelope, "event_id": "not-a-uuid"}),
            _pingpong_record(
                {
                    **valid_envelope,
                    "data": {**valid_envelope["data"], "message": "ping other"},
                }
            ),
        ]
        for candidate in invalid_records:
            holder["record"] = copy.deepcopy(candidate)
            with pytest.raises(AssertionError):
                module.test_http_kafka_event_contract_schema("unused")


def test_rendered_publish_failure_contract_returns_503_problem(
    pingpong_workspace: Path,
) -> None:
    source = (pingpong_workspace / "tests" / "integration" / "test_contract.py").read_text(
        encoding="utf-8"
    )
    assert "def test_http_publish_failure_returns_problem" in source
    assert "publisher=_FailingPublisher()" in source
    with _load_contract_module(pingpong_workspace, "pingpong") as module:
        module.test_http_publish_failure_returns_problem()
        publisher = module._FailingPublisher()
        publisher.close()
        publisher.ping()
        with pytest.raises(module.EventPublishError):
            publisher.publish_pong(object(), key=VALID_UUID)


def test_rendered_publish_failure_test_rejects_swallowed_publish_error(tmp_path: Path) -> None:
    rendered = _render_workspace("pingpong", tmp_path)
    workspace = rendered.workspace_root
    _apply_scripted_builder(workspace, "default")
    handler_path = (
        workspace / "src" / "pingpong" / "application" / "use_cases" / "publish_pong" / "handler.py"
    )
    handler = handler_path.read_text(encoding="utf-8")
    mutated = handler.replace(
        "from pingpong.application.contracts import (\n    EventPublisher,",
        "from pingpong.application.contracts import (\n    EventPublishError,\n    EventPublisher,",
    )
    mutated = mutated.replace(
        "        self._publisher.publish_pong(\n"
        "            PongData(ping_id=ping_id, message=message, ponged_at=_utc_now()),\n"
        "            key=ping_id,\n"
        "        )\n",
        "        try:\n"
        "            self._publisher.publish_pong(\n"
        "                PongData(ping_id=ping_id, message=message, ponged_at=_utc_now()),\n"
        "                key=ping_id,\n"
        "            )\n"
        "        except EventPublishError:\n"
        "            pass\n",
    )
    assert "except EventPublishError" in mutated
    assert mutated != handler
    handler_path.write_text(mutated, encoding="utf-8")
    with _load_contract_module(workspace, "pingpong") as module:
        with pytest.raises(AssertionError):
            module.test_http_publish_failure_returns_problem()


def test_rendered_publish_failure_content_type_uses_declared_media_type(tmp_path: Path) -> None:
    spec_dir = tmp_path / "variant-spec"
    shutil.copytree(REPO_ROOT / "specs" / "pingpong", spec_dir)
    openapi_path = spec_dir / "contracts" / "openapi.yaml"
    document = yaml.safe_load(openapi_path.read_text(encoding="utf-8"))
    response_503 = document["paths"]["/ping"]["post"]["responses"]["503"]
    schema = response_503["content"].pop("application/problem+json")["schema"]
    response_503["content"]["application/json"] = {"schema": schema}
    openapi_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    manifest = load_template_manifest()
    validated = run_deterministic_validation(spec_dir, manifest)
    assert validated.errors == []
    assert validated.spec is not None
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    planner_fixture = REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json"
    plan_payload = json.loads(planner_fixture.read_text(encoding="utf-8"))["structured"]["plan"]
    plan = Plan.model_validate(plan_payload).model_copy(update={"spec_digest": spec.spec_digest})
    rendered = render_workspace(
        spec=spec,
        plan=plan,
        manifest=manifest,
        run_dir=tmp_path / "variant-run",
        redactor=Redactor(),
    )
    workspace = rendered.workspace_root
    _apply_scripted_builder(workspace, "default")
    source = (workspace / "tests" / "integration" / "test_contract.py").read_text(encoding="utf-8")
    assert 'PUBLISH_FAILURE_CONTENT_TYPE = "application/json"' in source
    with _load_contract_module(workspace, "pingpong") as module:
        assert module.PUBLISH_FAILURE_CONTENT_TYPE == "application/json"
        assert module.ERROR_CONTENT_TYPE == "application/problem+json"


def test_rendered_capture_end_offsets_handles_missing_topic_and_partitions(
    pingpong_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _load_contract_module(pingpong_workspace, "pingpong") as module:

        class FakePartitionMetadata:
            def __init__(self, *, error: Any = None) -> None:
                self.error = error

        class FakeTopicMetadata:
            def __init__(
                self, *, error: Any = None, partitions: dict[int, Any] | None = None
            ) -> None:
                self.error = error
                self.partitions = partitions if partitions is not None else {}

        class FakeMetadata:
            def __init__(self) -> None:
                self.topics = {
                    "pingpong.pongs.v1": FakeTopicMetadata(
                        partitions={
                            0: FakePartitionMetadata(),
                            1: FakePartitionMetadata(),
                        }
                    ),
                    "empty.topic": FakeTopicMetadata(partitions={}),
                    "errored.topic": FakeTopicMetadata(
                        error=object(), partitions={0: FakePartitionMetadata()}
                    ),
                    "partition-errored.topic": FakeTopicMetadata(
                        partitions={0: FakePartitionMetadata(error=object())}
                    ),
                    "watermark-errored.topic": FakeTopicMetadata(
                        partitions={0: FakePartitionMetadata()}
                    ),
                }

        class FakeAdminClient:
            def __init__(self, config: dict[str, Any]) -> None:
                self.config = config

            def list_topics(self, timeout: float = -1) -> Any:
                return FakeMetadata()

        class FakeTopicPartition:
            def __init__(self, topic: str, partition: int) -> None:
                self.topic = topic
                self.partition = partition

        class FakeConsumer:
            def __init__(self, config: dict[str, Any]) -> None:
                self.config = config
                self.closed = False

            def get_watermark_offsets(
                self, partition: Any, timeout: float = -1, cached: bool = False
            ) -> tuple[int, int]:
                if partition.topic == "watermark-errored.topic":
                    raise RuntimeError("watermark unavailable")
                return 0, 40 + int(partition.partition)

            def close(self) -> None:
                self.closed = True

        monkeypatch.setattr(module, "AdminClient", FakeAdminClient)
        monkeypatch.setattr(module, "TopicPartition", FakeTopicPartition)
        monkeypatch.setattr(module, "Consumer", FakeConsumer)
        assert module._capture_end_offsets(
            "unused",
            ["pingpong.pongs.v1", "missing.topic"],
        ) == {
            "pingpong.pongs.v1": {0: 40, 1: 41},
            "missing.topic": None,
        }
        with pytest.raises(AssertionError, match="metadata error"):
            module._capture_end_offsets("unused", ["errored.topic"])
        with pytest.raises(AssertionError, match="no partitions"):
            module._capture_end_offsets("unused", ["empty.topic"])
        with pytest.raises(AssertionError, match="metadata error"):
            module._capture_end_offsets("unused", ["partition-errored.topic"])
        with pytest.raises(AssertionError, match="watermark lookup failed"):
            module._capture_end_offsets("unused", ["watermark-errored.topic"])


def test_consume_matching_ignores_retained_records_before_offset_boundary(
    pingpong_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _load_contract_module(pingpong_workspace, "pingpong") as module:
        envelope = _pingpong_envelope()
        old_message = _fake_kafka_message(envelope, offset=3)
        new_message = _fake_kafka_message(envelope, offset=5)
        other_partition_message = _fake_kafka_message(envelope, offset=10, partition=1)
        absent_topic_message = _fake_kafka_message(envelope, offset=0)
        observed_offsets: list[int] = []
        queue: list[Any] = []

        class FakeKafkaEventConsumer:
            def __init__(self, *, bootstrap_servers: str, group_id: str, topics: list[str]) -> None:
                self._topics = list(topics)
                self.closed = False

            def start(self) -> None:
                return None

            def poll(self, timeout: float | None = None) -> Any:
                if queue:
                    message = queue.pop(0)
                    observed_offsets.append(int(message.offset))
                    return message
                return None

            def close(self) -> None:
                self.closed = True

        monkeypatch.setattr(module, "KafkaEventConsumer", FakeKafkaEventConsumer)
        boundary = {"pingpong.pongs.v1": {0: 5}}
        queue[:] = [old_message]
        with pytest.raises(AssertionError):
            module._consume_matching(
                "unused",
                ["pingpong.pongs.v1"],
                VALID_UUID,
                event_type="pong",
                min_offsets=boundary,
                timeout_s=0.02,
            )
        assert observed_offsets == [3]
        queue[:] = [old_message, new_message]
        record = module._consume_matching(
            "unused",
            ["pingpong.pongs.v1"],
            VALID_UUID,
            event_type="pong",
            min_offsets=boundary,
            timeout_s=0.5,
        )
        assert record["topic"] == "pingpong.pongs.v1"
        assert record["key"] == VALID_UUID
        assert record["envelope"] == envelope

        observed_offsets.clear()
        queue[:] = [other_partition_message]
        with pytest.raises(AssertionError):
            module._consume_matching(
                "unused",
                ["pingpong.pongs.v1"],
                VALID_UUID,
                event_type="pong",
                min_offsets=boundary,
                timeout_s=0.02,
            )
        assert observed_offsets == [10]

        queue[:] = [other_partition_message, new_message]
        record = module._consume_matching(
            "unused",
            ["pingpong.pongs.v1"],
            VALID_UUID,
            event_type="pong",
            min_offsets=boundary,
            timeout_s=0.5,
        )
        assert record["envelope"] == envelope

        queue[:] = [absent_topic_message]
        record = module._consume_matching(
            "unused",
            ["pingpong.pongs.v1"],
            VALID_UUID,
            event_type="pong",
            min_offsets={"pingpong.pongs.v1": None},
            timeout_s=0.5,
        )
        assert record["envelope"] == envelope

        queue[:] = [new_message]
        with pytest.raises(AssertionError, match="missing offset boundary"):
            module._consume_matching(
                "unused",
                ["pingpong.pongs.v1"],
                VALID_UUID,
                event_type="pong",
                min_offsets={},
                timeout_s=0.02,
            )


def test_rendered_echo_chain_contract_expectations(echo_chain_workspace: Path) -> None:
    with _load_contract_module(echo_chain_workspace, "echo_chain") as module:
        assert module.HTTP_EVENT_TYPE == "echo.requested"
        assert module.CONSUMER_REQUEST_EVENT_TYPE == "echo.requested"
        assert module.CONSUMER_RESULT_EVENT_TYPE == "echo.completed"
        assert module.EVENT_CONTRACTS["echo.requested"]["topic"] == "echo-chain.requests.v1"
        assert module.EVENT_CONTRACTS["echo.completed"]["topic"] == "echo-chain.results.v1"
        assert module.EVENT_CONTRACTS["echo.requested"]["key"] == "echo_id"
        assert module.EVENT_CONTRACTS["echo.completed"]["key"] == "echo_id"

        request_envelope = {
            "event_id": VALID_UUID,
            "event_type": "echo.requested",
            "schema_version": 1,
            "source": "echo-chain",
            "occurred_at": VALID_TIMESTAMP,
            "data": {
                "echo_id": VALID_UUID,
                "text": "hello echo",
                "requested_at": VALID_TIMESTAMP,
            },
        }
        result_envelope = {
            "event_id": VALID_UUID,
            "event_type": "echo.completed",
            "schema_version": 1,
            "source": "echo-chain",
            "occurred_at": VALID_TIMESTAMP,
            "data": {
                "echo_id": VALID_UUID,
                "text": "hello echo",
                "length": 10,
                "completed_at": VALID_TIMESTAMP,
            },
        }
        request_record = {
            "topic": "echo-chain.requests.v1",
            "key": VALID_UUID,
            "envelope": request_envelope,
        }
        result_record = {
            "topic": "echo-chain.results.v1",
            "key": VALID_UUID,
            "envelope": result_envelope,
        }
        captures = {"echo_id": VALID_UUID}

        assert (
            module._assert_event_record_contract(
                request_record,
                "echo.requested",
                captures,
                require_dod_match=False,
            )
            == request_envelope
        )
        with pytest.raises(AssertionError):
            module._assert_event_record_contract(
                request_record,
                "echo.requested",
                captures,
                require_dod_match=True,
            )
        assert (
            module._assert_event_record_contract(
                result_record,
                "echo.completed",
                captures,
                require_dod_match=True,
            )
            == result_envelope
        )
        with pytest.raises(AssertionError):
            module._assert_event_record_contract(
                {
                    **result_record,
                    "topic": "echo-chain.results.v2",
                },
                "echo.completed",
                captures,
                require_dod_match=True,
            )
        with pytest.raises(AssertionError):
            module._assert_event_record_contract(
                {**result_record, "key": "other-key"},
                "echo.completed",
                captures,
                require_dod_match=True,
            )
