from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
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

        def fake_post_smoke(bootstrap: str) -> tuple[dict[str, Any], dict[str, Any]]:
            return valid_response, {"ping_id": VALID_UUID}

        def fake_consume(*args: Any, **kwargs: Any) -> dict[str, Any]:
            calls.append((args, kwargs))
            return holder["record"]

        monkeypatch.setattr(module, "_post_smoke", fake_post_smoke)
        monkeypatch.setattr(module, "_consume_matching", fake_consume)

        module.test_http_kafka_event_contract_schema("unused")
        assert len(calls) == 1
        args, kwargs = calls[0]
        assert args[0] == "unused"
        assert args[1] == [module.EVENT_CONTRACTS[module.HTTP_EVENT_TYPE]["topic"]]
        assert kwargs["event_type"] == module.HTTP_EVENT_TYPE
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
