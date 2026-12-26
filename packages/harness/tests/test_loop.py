from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from factory_harness.digests import sha256_bytes
from factory_harness.limits import LimitExceeded, LimitTracker, RunLimits
from factory_harness.loop import MAX_TOOL_LOOP_OUTPUT_TOKENS, run_tool_loop
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import (
    ModelMessage,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
)
from factory_harness.redaction import Redactor
from factory_harness.stage_config import StageConfig, StageLimitsRef
from factory_harness.state.store import RunStore
from factory_harness.tools import (
    FileDigest,
    ToolExecutor,
    WorkspacePolicy,
    build_workspace_tool_registry,
)

RUN_ID = "20261226T120000Z-demo-b1c2d3"
STAGE = "builder"


class _FakeAdapter:
    def __init__(self, responses: list[ModelResponse | BaseException]) -> None:
        self.responses = list(responses)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        item = self.responses[index]
        if isinstance(item, BaseException):
            raise item
        return item


def _tool_call(name: str, arguments: dict[str, Any], call_id: str) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _response(calls: list[dict[str, Any]]) -> ModelResponse:
    return ModelResponse(
        content=None,
        tool_calls=calls,
        tokens_in=10,
        tokens_out=4,
        finish_reason="tool_calls",
    )


def _stage_config(
    *, max_calls: int = 10, max_tool_calls: int = 10, max_tokens: int = 80_000
) -> StageConfig:
    return StageConfig(
        config_version="1",
        prompt_version="test-v1",
        prompt_id="test-v1",
        prompt="Use workspace tools and finish_stage.",
        skills=["workspace-rules"],
        tool_allowlist=["list_files", "read_file", "write_file", "finish_stage"],
        context_recipe=["plan", "file_manifest"],
        guardrails=["untrusted data", "no protected edits"],
        output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
        limits=StageLimitsRef(
            stage=STAGE,
            max_calls=max_calls,
            max_tool_calls=max_tool_calls,
            max_tokens=max_tokens,
            max_wall_clock_s=600,
        ),
    )


def _setup(tmp_path: Path) -> tuple[Path, WorkspacePolicy, RunStore, HarnessMetrics, LimitTracker]:
    workspace = tmp_path / RUN_ID / "workspace" / "demo"
    (workspace / "src" / "demo" / "domain").mkdir(parents=True)
    (workspace / "tests" / "unit").mkdir(parents=True)
    readme = workspace / "README.md"
    readme.write_text("# Protected\n", encoding="utf-8")
    policy = WorkspacePolicy(
        service_name="demo",
        package="demo",
        template_version="0.1.0",
        template_manifest_digest="sha256:" + "a" * 64,
        writable_globs=[
            "src/demo/domain/**",
            "src/demo/application/use_cases/**",
            "tests/unit/**",
        ],
        protected_files=[FileDigest(path="README.md", sha256=sha256_bytes(readme.read_bytes()))],
    )
    manifest_path = workspace / ".factory" / "protected_manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(policy.model_dump_json(), encoding="utf-8")
    store = RunStore(tmp_path / RUN_ID / "state.sqlite3")
    store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
    metrics = HarnessMetrics()
    metrics.record_stage_started(STAGE)
    limits = LimitTracker(RunLimits(max_iterations=20, max_tool_calls=20, max_tokens=200_000))
    limits.begin_stage(STAGE)
    return workspace, policy, store, metrics, limits


def _run(
    *,
    workspace: Path,
    policy: WorkspacePolicy,
    store: RunStore,
    metrics: HarnessMetrics,
    limits: LimitTracker,
    adapter: _FakeAdapter,
    config: StageConfig | None = None,
):
    registry = build_workspace_tool_registry()
    stage_config = config or _stage_config()
    limits.begin_stage(STAGE, stage_config.limits.resolve(limits.limits.stages))
    executor = ToolExecutor(
        registry=registry,
        store=store,
        run_id=RUN_ID,
        stage=STAGE,
        limits=limits,
        metrics=metrics,
        redactor=Redactor(),
        workspace=workspace,
        policy=policy,
        allowlist=list(stage_config.tool_allowlist),
    )
    return run_tool_loop(
        store=store,
        run_id=RUN_ID,
        stage=STAGE,
        adapter=adapter,
        adapter_name="scripted",
        scenario="default",
        limits=limits,
        metrics=metrics,
        redactor=Redactor(),
        stage_config=stage_config,
        model_alias="scripted",
        base_messages=[
            ModelMessage(role="system", content="Builder policy."),
            ModelMessage(role="user", content="<data>plan</data>"),
        ],
        registry=registry,
        executor=executor,
    )


def _metric_value(metrics: HarnessMetrics, family: str, **labels: str) -> float:
    for sample in metrics.snapshot_summary()[family]["samples"]:
        if sample["labels"] == labels and not sample["name"].endswith(
            ("_sum", "_count", "_bucket")
        ):
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family} {labels}")


def test_tool_loop_multiturn_only_exposes_workspace_tools_and_records_evidence(
    tmp_path: Path,
) -> None:
    workspace, policy, store, metrics, limits = _setup(tmp_path)
    try:
        adapter = _FakeAdapter(
            [
                _response(
                    [
                        _tool_call("read_file", {"path": "README.md"}, "c1"),
                        _tool_call("list_files", {}, "c2"),
                    ]
                ),
                _response(
                    [
                        _tool_call(
                            "write_file",
                            {"path": "src/demo/domain/rule.py", "content": "VALUE = 1\n"},
                            "c3",
                        ),
                        _tool_call("shell", {"command": "id"}, "c4"),
                    ]
                ),
                _response([_tool_call("finish_stage", {"summary": "implemented"}, "c5")]),
            ]
        )
        result = _run(
            workspace=workspace,
            policy=policy,
            store=store,
            metrics=metrics,
            limits=limits,
            adapter=adapter,
        )
        assert result.turns == 3
        assert result.model_calls == 3
        assert result.tool_calls == 5
        assert result.finish_arguments["status"] == "finished"
        assert (workspace / "src/demo/domain/rule.py").read_text(encoding="utf-8") == "VALUE = 1\n"

        assert len(adapter.requests) == 3
        for request in adapter.requests:
            assert request.tool_schemas is not None
            assert {schema["function"]["name"] for schema in request.tool_schemas} == {
                "list_files",
                "read_file",
                "write_file",
                "finish_stage",
            }
            assert request.response_schema is None
            assert request.metadata["stage"] == STAGE
        second_messages = adapter.requests[1].messages
        assert any(
            message.role == "assistant" and message.tool_calls for message in second_messages
        )
        assert any(message.role == "tool" for message in second_messages)
        assert any(
            "README.md" in message.content for message in second_messages if message.role == "tool"
        )

        rows = store.list_tool_calls(RUN_ID)
        assert [(row["tool_name"], row["status"]) for row in rows] == [
            ("read_file", "committed"),
            ("list_files", "committed"),
            ("write_file", "committed"),
            ("shell", "failed"),
            ("finish_stage", "committed"),
        ]
        trace = store.list_trace_events(RUN_ID)
        events = [row["event"] for row in trace]
        assert events.count("model_request") == 3
        assert events.count("model_response") == 3
        assert events.count("tool_call") == 5
        assert events.count("tool_result") == 5
        assert (
            _metric_value(
                metrics,
                "factory_harness_model_calls_total",
                stage=STAGE,
                adapter="scripted",
                outcome="success",
            )
            == 3.0
        )
        assert (
            _metric_value(
                metrics,
                "factory_harness_tool_calls_total",
                stage=STAGE,
                tool="write_file",
                outcome="success",
            )
            == 1.0
        )
        assert (
            _metric_value(
                metrics,
                "factory_harness_tool_calls_total",
                stage=STAGE,
                tool="other",
                outcome="rejected",
            )
            == 1.0
        )
        assert (
            _metric_value(
                metrics,
                "factory_harness_context_tokens",
                stage=STAGE,
                kind="available",
            )
            == 80_000.0
        )
        assert (
            _metric_value(
                metrics,
                "factory_harness_context_tokens",
                stage=STAGE,
                kind="selected",
            )
            > 0
        )
    finally:
        store.close()


def test_tool_loop_schema_retry_then_success(tmp_path: Path) -> None:
    workspace, policy, store, metrics, limits = _setup(tmp_path)
    try:
        adapter = _FakeAdapter(
            [
                ModelResponse(tool_calls=[], tokens_in=5, tokens_out=1),
                _response([_tool_call("finish_stage", {"summary": "fixed"}, "c1")]),
            ]
        )
        result = _run(
            workspace=workspace,
            policy=policy,
            store=store,
            metrics=metrics,
            limits=limits,
            adapter=adapter,
        )
        assert result.turns == 2
        assert len(adapter.requests) == 2
        assert any(
            "no tool calls" in message.content
            for message in adapter.requests[1].messages
            if message.role == "user"
        )
        assert limits.counters()["schema_retries"] == 1
        assert (
            _metric_value(
                metrics,
                "factory_harness_model_calls_total",
                stage=STAGE,
                adapter="scripted",
                outcome="invalid",
            )
            == 1.0
        )
        assert (
            _metric_value(
                metrics,
                "factory_harness_model_schema_retries_total",
                stage=STAGE,
            )
            == 1.0
        )
    finally:
        store.close()


def test_tool_loop_invalid_responses_exhaust_schema_retries(tmp_path: Path) -> None:
    workspace, policy, store, metrics, limits = _setup(tmp_path)
    try:
        adapter = _FakeAdapter([ModelResponse(tool_calls=[], tokens_in=1, tokens_out=1)])
        with pytest.raises(ModelOutputInvalid) as exc:
            _run(
                workspace=workspace,
                policy=policy,
                store=store,
                metrics=metrics,
                limits=limits,
                adapter=adapter,
            )
        assert exc.value.error_code == "model_output_invalid"
        assert len(adapter.requests) == 3
        assert len(store.list_model_calls(RUN_ID)) == 3
        assert limits.counters()["schema_retries"] == 2
        assert (
            _metric_value(
                metrics,
                "factory_harness_model_errors_total",
                stage=STAGE,
                status="model_output_invalid",
            )
            == 1.0
        )
    finally:
        store.close()


def test_tool_loop_enforces_tool_call_and_stage_call_limits(tmp_path: Path) -> None:
    workspace, policy, store, metrics, limits = _setup(tmp_path)
    try:
        adapter = _FakeAdapter(
            [
                _response(
                    [
                        _tool_call(
                            "write_file",
                            {"path": "src/demo/domain/a.py", "content": "A = 1\n"},
                            "c1",
                        ),
                        _tool_call(
                            "write_file",
                            {"path": "src/demo/domain/b.py", "content": "B = 1\n"},
                            "c2",
                        ),
                    ]
                )
            ]
        )
        with pytest.raises(LimitExceeded) as exc:
            _run(
                workspace=workspace,
                policy=policy,
                store=store,
                metrics=metrics,
                limits=limits,
                adapter=adapter,
                config=_stage_config(max_tool_calls=1),
            )
        assert exc.value.limit_name == "tool_calls"
        assert (workspace / "src/demo/domain/a.py").is_file()
        assert not (workspace / "src/demo/domain/b.py").exists()
        rows = store.list_tool_calls(RUN_ID)
        assert len(rows) == 1
        assert rows[0]["status"] == "committed"
    finally:
        store.close()

    workspace2, policy2, store2, metrics2, limits2 = _setup(tmp_path / "second")
    try:
        adapter2 = _FakeAdapter(
            [
                _response([_tool_call("list_files", {}, "c1")]),
                _response([_tool_call("finish_stage", {"summary": "too late"}, "c2")]),
            ]
        )
        with pytest.raises(LimitExceeded) as exc2:
            _run(
                workspace=workspace2,
                policy=policy2,
                store=store2,
                metrics=metrics2,
                limits=limits2,
                adapter=adapter2,
                config=_stage_config(max_calls=1),
            )
        assert exc2.value.limit_name == "iterations"
        assert len(adapter2.requests) == 1
    finally:
        store2.close()


def test_tool_loop_handles_model_unavailable(tmp_path: Path) -> None:
    workspace, policy, store, metrics, limits = _setup(tmp_path)
    try:
        adapter = _FakeAdapter([ModelUnavailableError("offline")])
        with pytest.raises(ModelUnavailableError):
            _run(
                workspace=workspace,
                policy=policy,
                store=store,
                metrics=metrics,
                limits=limits,
                adapter=adapter,
            )
        calls = store.list_model_calls(RUN_ID)
        assert len(calls) == 1
        assert calls[0]["status"] == "failed"
        assert calls[0]["error_code"] == "model_unavailable"
        assert (
            _metric_value(
                metrics,
                "factory_harness_model_errors_total",
                stage=STAGE,
                status="model_unavailable",
            )
            == 1.0
        )
    finally:
        store.close()


def test_tool_loop_uses_configured_timeout_and_large_output_budget(tmp_path: Path) -> None:
    workspace, policy, store, metrics, _ = _setup(tmp_path)
    limits = LimitTracker(
        RunLimits(
            max_iterations=20,
            max_tool_calls=20,
            max_tokens=200_000,
            model_call_timeout_s=480,
        )
    )
    try:
        adapter = _FakeAdapter([_response([_tool_call("finish_stage", {"summary": "ok"}, "c1")])])
        result = _run(
            workspace=workspace,
            policy=policy,
            store=store,
            metrics=metrics,
            limits=limits,
            adapter=adapter,
        )
        assert result.model_calls == 1
        request = adapter.requests[0]
        assert request.max_output_tokens == MAX_TOOL_LOOP_OUTPUT_TOKENS
        assert request.max_output_tokens == 65536
        assert request.timeout_s == 480
    finally:
        store.close()
