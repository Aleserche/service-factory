from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_harness.digests import sha256_bytes
from factory_harness.economics.recorder import (
    EconomicsRecorder,
    RecordingModelAdapter,
    bind_economics,
)
from factory_harness.economics.scope import call_scope
from factory_harness.faults import FaultController, FaultInjectingAdapter, FaultPlan, ModelFault
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.loop import run_tool_loop
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
    ModelUsage,
    OpenAICompatibleAdapter,
    RoutingAdapter,
    ScriptedAdapter,
    call_model_structured,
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

RUN_ID = "20261227T120000Z-recorder-a1b2c3"


def _setup(tmp_path: Path) -> RunStore:
    store = RunStore(tmp_path / "state.sqlite3")
    store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
    return store


def _start_call(store: RunStore, **kwargs: Any) -> tuple[int, int]:
    return store.start_model_call(
        RUN_ID,
        kwargs.get("stage", "spec_gate"),
        "default",
        kwargs.get("request_digest", "sha256:" + "a" * 64),
        kwargs.get("adapter", "fake"),
        attempt=kwargs.get("attempt", 1),
    )


class _SequenceAdapter:
    def __init__(self, responses: list[ModelResponse | BaseException]) -> None:
        self.responses = list(responses)
        self.requests: list[ModelRequest] = []
        self.model = "fake-model"

    def resolved_model_id(self, request: ModelRequest) -> str:
        return request.model or self.model

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _request(call_index: int = 1, stage: str = "spec_gate") -> ModelRequest:
    return ModelRequest(
        model="fake-model",
        messages=[ModelMessage(role="user", content="hello")],
        metadata={
            "run_id": RUN_ID,
            "stage": stage,
            "attempt": 1,
            "model_call_index": call_index,
            "scenario": "default",
        },
    )


def test_recording_adapter_records_measured_usage_once_and_context(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        call_id, _ = _start_call(store)
        inner = _SequenceAdapter(
            [
                ModelResponse(
                    content="ok",
                    tokens_in=10,
                    tokens_out=4,
                    finish_reason="stop",
                    usage=ModelUsage(
                        input_tokens=10,
                        output_tokens=4,
                        cached_input_tokens=6,
                        cache_write_tokens=2,
                        reasoning_tokens=1,
                        total_tokens=14,
                        total_tokens_source="derived",
                        provider_reported_cost=0.01,
                        provider_cost_currency="USD",
                        source="provider_reported",
                        semantics="openai_chat_completions_v1",
                    ),
                )
            ]
        )
        recorder = EconomicsRecorder(store=store, run_id=RUN_ID, redactor=Redactor())
        adapter = RecordingModelAdapter(inner, recorder, provider="alpha", adapter_kind="custom")
        with call_scope(call_id, reason="initial", request_digest="sha256:" + "a" * 64):
            response = adapter.complete(_request())
        assert response.tokens_in == 10
        requests = store.list_model_api_requests(RUN_ID)
        assert len(requests) == 1
        row = requests[0]
        assert row["logical_call_id"] == call_id
        assert row["provider"] == "alpha"
        assert row["adapter"] == "custom"
        assert row["model_id"] == "fake-model"
        assert row["reason"] == "initial"
        assert row["fallback_index"] == 0
        assert row["status"] == "completed"
        assert row["outcome"] == "success"
        assert row["billing_status"] == "measured"
        assert row["usage_source"] == "provider_reported"
        assert row["input_tokens"] == 10
        assert row["output_tokens"] == 4
        assert row["cached_input_tokens"] == 6
        assert row["cache_write_tokens"] == 2
        assert row["reasoning_tokens"] == 1
        assert row["total_tokens"] == 14
        assert row["provider_reported_cost"] == 0.01
        assert row["provider_cost_currency"] == "USD"
        assert row["duration_ms"] is not None
        contexts = store.list_model_contexts(RUN_ID)
        assert len(contexts) == 1
        assert contexts[0]["logical_call_id"] == call_id
        assert contexts[0]["selected_context_tokens"] == 1
        assert len(store.list_context_units(RUN_ID)) == 1
    finally:
        store.close()


def test_missing_usage_is_recorded_unavailable_not_zero(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        call_id, _ = _start_call(store)
        inner = _SequenceAdapter(
            [
                ModelResponse(
                    content="ok",
                    usage=ModelUsage(source="unavailable", semantics="openai_chat_completions_v1"),
                )
            ]
        )
        recorder = EconomicsRecorder(store=store, run_id=RUN_ID, redactor=Redactor())
        adapter = RecordingModelAdapter(inner, recorder, provider="p", adapter_kind="custom")
        with call_scope(call_id, reason="initial"):
            adapter.complete(_request())
        row = store.list_model_api_requests(RUN_ID)[0]
        assert row["usage_source"] == "unavailable"
        assert row["billing_status"] == "unknown"
        assert row["input_tokens"] is None
        assert row["output_tokens"] is None
        assert row["total_tokens"] is None
    finally:
        store.close()


def test_schema_retry_uses_new_logical_call_and_reason(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        inner = _SequenceAdapter(
            [
                ModelResponse(structured={"ok": False}, tokens_in=2, tokens_out=1),
                ModelResponse(structured={"ok": True}, tokens_in=3, tokens_out=1),
            ]
        )
        recorder = EconomicsRecorder(store=store, run_id=RUN_ID, redactor=Redactor())
        adapter = RecordingModelAdapter(inner, recorder, provider="p", adapter_kind="custom")
        limits = LimitTracker(RunLimits(max_schema_retries=2))
        limits.begin_stage("spec_gate")
        metrics = HarnessMetrics()
        metrics.record_stage_started("spec_gate")

        def validator(value: Any) -> str:
            if not value.get("ok"):
                raise ValueError("not ok")
            return "ok"

        result = call_model_structured(
            store=store,
            run_id=RUN_ID,
            stage="spec_gate",
            adapter=adapter,
            adapter_name="custom",
            scenario="default",
            limits=limits,
            request_builder=lambda call_index, attempt, previous: ModelRequest(
                model="fake-model",
                messages=[ModelMessage(role="user", content=f"attempt {attempt} {previous}")],
                metadata={"stage": "spec_gate"},
            ),
            validator=validator,
            metrics=metrics,
        )
        assert result.attempts == 2
        rows = store.list_model_api_requests(RUN_ID)
        assert [(row["model_call_index"], row["reason"], row["status"]) for row in rows] == [
            (1, "initial", "completed"),
            (2, "schema_retry", "completed"),
        ]
        assert len({row["logical_call_id"] for row in rows}) == 2
    finally:
        store.close()


def test_routing_fallback_records_one_logical_call_two_physical_requests(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        primary = _SequenceAdapter([ModelUnavailableError("unavailable")])
        fallback = _SequenceAdapter(
            [
                ModelResponse(
                    structured={"ok": True},
                    tokens_in=5,
                    tokens_out=2,
                    usage=ModelUsage(
                        input_tokens=5,
                        output_tokens=2,
                        total_tokens=7,
                        total_tokens_source="derived",
                        source="provider_reported",
                        semantics="openai_chat_completions_v1",
                    ),
                )
            ]
        )
        router = RoutingAdapter(
            {"default": ["primary/model-a", "fallback/model-b"]},
            {"primary": primary, "fallback": fallback},
        )
        adapter = bind_economics(router, store=store, run_id=RUN_ID, redactor=Redactor())
        limits = LimitTracker(RunLimits(max_schema_retries=0))
        limits.begin_stage("spec_gate")

        result = call_model_structured(
            store=store,
            run_id=RUN_ID,
            stage="spec_gate",
            adapter=adapter,
            adapter_name="router",
            scenario="default",
            limits=limits,
            request_builder=lambda call_index, attempt, previous: ModelRequest(
                model="primary/model-a",
                messages=[ModelMessage(role="user", content="hello")],
                metadata={"stage": "spec_gate"},
            ),
            validator=lambda value: value["ok"],
        )
        assert result.structured is True
        rows = store.list_model_api_requests(RUN_ID)
        assert len(rows) == 2
        assert rows[0]["logical_call_id"] == rows[1]["logical_call_id"]
        assert rows[0]["provider"] == "primary"
        assert rows[0]["model_id"] == "model-a"
        assert rows[0]["fallback_index"] == 0
        assert rows[0]["reason"] == "initial"
        assert rows[0]["status"] == "failed"
        assert rows[0]["billing_status"] == "unknown"
        assert rows[1]["provider"] == "fallback"
        assert rows[1]["model_id"] == "model-b"
        assert rows[1]["fallback_index"] == 1
        assert rows[1]["reason"] == "provider_fallback"
        assert rows[1]["status"] == "completed"
        assert len(store.list_model_calls(RUN_ID)) == 1
    finally:
        store.close()


def test_cached_response_replays_without_new_paid_request(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        fixtures = tmp_path / "fixtures"
        stage_dir = fixtures / "default" / "spec_gate"
        stage_dir.mkdir(parents=True)
        (stage_dir / "1.json").write_text(
            json.dumps(
                {
                    "structured": {"findings": []},
                    "tokens_in": 10,
                    "tokens_out": 2,
                    "finish_reason": "stop",
                    "tool_calls": [],
                }
            ),
            encoding="utf-8",
        )
        adapter = bind_economics(
            ScriptedAdapter(fixtures), store=store, run_id=RUN_ID, redactor=Redactor()
        )
        limits = LimitTracker(RunLimits(max_schema_retries=0))
        limits.begin_stage("spec_gate")
        kwargs: dict[str, Any] = dict(
            store=store,
            run_id=RUN_ID,
            stage="spec_gate",
            adapter=adapter,
            adapter_name="scripted",
            scenario="default",
            limits=limits,
            request_builder=lambda call_index, attempt, previous: ModelRequest(
                model="scripted",
                messages=[ModelMessage(role="user", content="hello")],
                metadata={"stage": "spec_gate"},
            ),
            validator=lambda value: value,
            start_call_index=1,
        )
        first = call_model_structured(**kwargs)
        assert first.cached is False
        limits.begin_stage("spec_gate")
        second = call_model_structured(**kwargs)
        assert second.cached is True
        rows = store.list_model_api_requests(RUN_ID)
        assert len(rows) == 1
        assert rows[0]["usage_source"] == "scripted_fixture"
        assert rows[0]["billing_status"] == "fixture"
        assert rows[0]["input_tokens"] == 10
        assert len(store.list_model_contexts(RUN_ID)) == 1
    finally:
        store.close()


def test_duplicate_response_fault_creates_no_second_paid_request(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        fixtures = tmp_path / "fixtures"
        stage_dir = fixtures / "default" / "builder"
        stage_dir.mkdir(parents=True)
        (stage_dir / "1.json").write_text(
            json.dumps({"content": "ok", "tokens_in": 4, "tokens_out": 1}), encoding="utf-8"
        )
        plan = FaultPlan(
            scenario="dup",
            model_faults=[ModelFault(kind="duplicate_response", stage="builder", call_index=2)],
        )
        adapter = FaultInjectingAdapter(ScriptedAdapter(fixtures), FaultController(plan))
        adapter = bind_economics(adapter, store=store, run_id=RUN_ID, redactor=Redactor())
        first = adapter.complete(_request(call_index=1, stage="builder"))
        second = adapter.complete(_request(call_index=2, stage="builder"))
        assert second.content == first.content
        assert len(store.list_model_api_requests(RUN_ID)) == 1
    finally:
        store.close()


def test_interrupted_pending_request_is_preserved_and_resume_retry_is_new(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        call_id, _ = _start_call(store, stage="builder")
        pending_request_id = store.start_model_api_request(
            RUN_ID,
            logical_call_id=call_id,
            stage="builder",
            model_call_index=1,
            attempt=1,
            scenario="default",
            request_digest="sha256:" + "a" * 64,
            provider="p",
            adapter="custom",
            model_id="fake-model",
            reason="initial",
            fallback_index=0,
            repair_cycle=None,
        )
        assert store.interrupt_pending_model_api_requests(RUN_ID) == 1
        recorder = EconomicsRecorder(store=store, run_id=RUN_ID, redactor=Redactor())
        inner = _SequenceAdapter([ModelResponse(content="ok")])
        adapter = RecordingModelAdapter(inner, recorder, provider="p", adapter_kind="custom")
        with call_scope(call_id, reason="resume_recovery"):
            adapter.complete(_request(stage="builder"))
        rows = store.list_model_api_requests(RUN_ID)
        assert len(rows) == 2
        assert rows[0]["id"] == pending_request_id
        assert rows[0]["status"] == "interrupted"
        assert rows[0]["billing_status"] == "unknown"
        assert rows[1]["status"] == "completed"
        assert rows[1]["reason"] == "resume_recovery"
    finally:
        store.close()


def test_replayed_invalid_cached_response_does_not_duplicate_schema_retry_event(
    tmp_path: Path,
) -> None:
    store = _setup(tmp_path)
    try:
        inner = _SequenceAdapter(
            [
                ModelResponse(structured={"ok": False}, tokens_in=2, tokens_out=1),
                ModelResponse(structured={"ok": True}, tokens_in=3, tokens_out=1),
            ]
        )
        recorder = EconomicsRecorder(store=store, run_id=RUN_ID, redactor=Redactor())
        adapter = RecordingModelAdapter(inner, recorder, provider="p", adapter_kind="custom")

        def validator(value: Any) -> str:
            if not value.get("ok"):
                raise ValueError("not ok")
            return "ok"

        def run_once() -> str:
            limits = LimitTracker(RunLimits(max_schema_retries=2))
            limits.begin_stage("spec_gate")
            result = call_model_structured(
                store=store,
                run_id=RUN_ID,
                stage="spec_gate",
                adapter=adapter,
                adapter_name="custom",
                scenario="default",
                limits=limits,
                request_builder=lambda call_index, attempt, previous: ModelRequest(
                    model="fake-model",
                    messages=[ModelMessage(role="user", content=f"attempt {attempt} {previous}")],
                    metadata={"stage": "spec_gate"},
                ),
                validator=validator,
                start_call_index=1,
            )
            return result.structured

        assert run_once() == "ok"
        assert store.counter_event_counts(RUN_ID).get("schema_retry") == 1
        assert run_once() == "ok"
        assert store.counter_event_counts(RUN_ID).get("schema_retry") == 1
        assert len(store.list_model_api_requests(RUN_ID)) == 2
    finally:
        store.close()


def test_real_openai_adapter_is_wrapped_by_bind_economics(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        call_id, _ = _start_call(store)
        inner = OpenAICompatibleAdapter(base_url="http://localhost:9/v1", model="m", api_key="")
        adapter = bind_economics(inner, store=store, run_id=RUN_ID, redactor=Redactor())
        assert isinstance(adapter, RecordingModelAdapter)
        # The wrapper is used by call_model_structured; the transport is never called here.
        assert callable(adapter.complete)
        assert call_id == store.list_model_calls(RUN_ID)[0]["id"]
    finally:
        store.close()


def test_failed_response_with_reported_usage_is_preserved(tmp_path: Path) -> None:
    store = _setup(tmp_path)
    try:
        call_id, _ = _start_call(store)
        usage = ModelUsage(
            input_tokens=9,
            output_tokens=3,
            total_tokens=12,
            total_tokens_source="provider_reported",
            source="provider_reported",
            semantics="openai_chat_completions_v1",
        )
        inner = _SequenceAdapter([ModelUnavailableError("invalid choices", usage=usage)])
        recorder = EconomicsRecorder(store=store, run_id=RUN_ID, redactor=Redactor())
        adapter = RecordingModelAdapter(inner, recorder, provider="p", adapter_kind="custom")
        with call_scope(call_id, reason="initial"):
            try:
                adapter.complete(_request())
            except ModelUnavailableError:
                pass
            else:  # pragma: no cover
                raise AssertionError("expected ModelUnavailableError")
        row = store.list_model_api_requests(RUN_ID)[0]
        assert row["status"] == "failed"
        assert row["outcome"] == "unavailable"
        assert row["billing_status"] == "measured"
        assert row["usage_source"] == "provider_reported"
        assert row["input_tokens"] == 9
        assert row["output_tokens"] == 3
        assert row["total_tokens"] == 12
    finally:
        store.close()


def test_tool_loop_records_resume_recovery_schema_retry_tool_continuation_and_repair_cycle(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace" / "demo"
    (workspace / "src" / "demo" / "domain").mkdir(parents=True)
    (workspace / "tests" / "unit").mkdir(parents=True)
    readme = workspace / "README.md"
    readme.write_text("# Protected\n", encoding="utf-8")
    policy = WorkspacePolicy(
        service_name="demo",
        package="demo",
        template_version="0.1.0",
        template_manifest_digest="sha256:" + "a" * 64,
        writable_globs=["src/demo/domain/**", "tests/unit/**"],
        protected_files=[FileDigest(path="README.md", sha256=sha256_bytes(readme.read_bytes()))],
    )
    manifest = workspace / ".factory" / "protected_manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(policy.model_dump_json(), encoding="utf-8")

    store = RunStore(tmp_path / "state.sqlite3")
    try:
        store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
        pending_call_id, _ = _start_call(store, stage="builder")
        store.start_model_api_request(
            RUN_ID,
            logical_call_id=pending_call_id,
            stage="builder",
            model_call_index=1,
            attempt=1,
            scenario="default",
            request_digest="sha256:" + "a" * 64,
            provider="p",
            adapter="custom",
            model_id="fake-model",
            reason="initial",
            fallback_index=0,
            repair_cycle=1,
        )
        store.interrupt_pending_model_api_requests(RUN_ID)

        stage_config = StageConfig(
            config_version="1",
            prompt_version="test-v1",
            prompt_id="test-v1",
            prompt="Use workspace tools.",
            skills=["workspace-rules"],
            tool_allowlist=["list_files", "finish_stage"],
            context_recipe=["plan"],
            guardrails=["no protected edits"],
            output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
            limits=StageLimitsRef(
                stage="builder",
                max_calls=10,
                max_tool_calls=10,
                max_tokens=80_000,
                max_wall_clock_s=600,
            ),
        )
        limits = LimitTracker(RunLimits(max_iterations=20, max_tool_calls=20, max_tokens=200_000))
        limits.begin_stage("builder", stage_config.limits.resolve(limits.limits.stages))
        metrics = HarnessMetrics()
        metrics.record_stage_started("builder")
        registry = build_workspace_tool_registry()
        executor = ToolExecutor(
            registry=registry,
            store=store,
            run_id=RUN_ID,
            stage="builder",
            limits=limits,
            metrics=metrics,
            redactor=Redactor(),
            workspace=workspace,
            policy=policy,
            allowlist=list(stage_config.tool_allowlist),
        )
        usage = ModelUsage(
            input_tokens=5,
            output_tokens=2,
            total_tokens=7,
            total_tokens_source="derived",
            source="scripted_fixture",
            semantics="scripted_fixture_v1",
        )
        inner = _SequenceAdapter(
            [
                ModelResponse(content="no tools", usage=usage),
                ModelResponse(
                    tool_calls=[
                        {
                            "id": "call_list",
                            "type": "function",
                            "function": {"name": "list_files", "arguments": "{}"},
                        }
                    ],
                    finish_reason="tool_calls",
                    usage=usage,
                ),
                ModelResponse(
                    tool_calls=[
                        {
                            "id": "call_finish",
                            "type": "function",
                            "function": {
                                "name": "finish_stage",
                                "arguments": json.dumps({"summary": "done"}),
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                    usage=usage,
                ),
            ]
        )
        recorder = EconomicsRecorder(store=store, run_id=RUN_ID, redactor=Redactor())
        adapter = RecordingModelAdapter(inner, recorder, provider="p", adapter_kind="custom")
        run_tool_loop(
            store=store,
            run_id=RUN_ID,
            stage="builder",
            adapter=adapter,
            adapter_name="custom",
            scenario="default",
            limits=limits,
            metrics=metrics,
            redactor=Redactor(),
            stage_config=stage_config,
            model_alias="fake-model",
            base_messages=[
                ModelMessage(role="system", content="policy"),
                ModelMessage(role="user", content="task"),
            ],
            registry=registry,
            executor=executor,
            start_call_index=1,
            start_tool_sequence=1,
            repair_cycle=2,
        )

        rows = store.list_model_api_requests(RUN_ID)
        assert [(row["status"], row["reason"], row["repair_cycle"]) for row in rows] == [
            ("interrupted", "initial", 1),
            ("completed", "resume_recovery", 2),
            ("completed", "schema_retry", 2),
            ("completed", "tool_continuation", 2),
        ]
        assert rows[0]["billing_status"] == "unknown"
        assert rows[1]["billing_status"] == "fixture"
    finally:
        store.close()
