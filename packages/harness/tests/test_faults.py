from __future__ import annotations

import json
from pathlib import Path
from typing import NoReturn

import pytest
from factory_harness.digests import sha256_bytes
from factory_harness.faults import (
    FaultController,
    FaultInjectingAdapter,
    FaultPlan,
    InjectedCrash,
    ModelFault,
    ToolFault,
    load_fault_plan,
)
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.loop import run_tool_loop
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import ModelMessage, ModelRequest, ModelResponse
from factory_harness.redaction import Redactor
from factory_harness.stage_config import StageConfig, StageLimitsRef
from factory_harness.state.store import RunStore
from factory_harness.tools import (
    PROTECTED_MANIFEST_REL,
    FileDigest,
    ToolExecutor,
    WorkspacePolicy,
    build_workspace_tool_registry,
    load_workspace_policy,
)
from pydantic import ValidationError

RUN_ID = "20261226T130000Z-demo-c1d2e3"
STAGE = "builder"


def _crash() -> NoReturn:
    raise InjectedCrash()


def _make_env(
    tmp_path: Path,
) -> tuple[Path, WorkspacePolicy, RunStore, HarnessMetrics, LimitTracker]:
    workspace = tmp_path / RUN_ID / "workspace" / "demo"
    (workspace / "src" / "demo" / "domain").mkdir(parents=True)
    (workspace / "src" / "demo" / "application" / "use_cases").mkdir(parents=True)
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
    policy_path = workspace / PROTECTED_MANIFEST_REL
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_path.write_text(json.dumps(policy.model_dump(mode="json")), encoding="utf-8")
    store = RunStore(tmp_path / RUN_ID / "state.sqlite3")
    store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
    metrics = HarnessMetrics()
    limits = LimitTracker(RunLimits())
    limits.begin_stage(STAGE)
    return workspace, load_workspace_policy(workspace), store, metrics, limits


def _executor(
    *,
    workspace: Path,
    policy: WorkspacePolicy,
    store: RunStore,
    metrics: HarnessMetrics,
    limits: LimitTracker,
    controller: FaultController | None,
) -> ToolExecutor:
    return ToolExecutor(
        registry=build_workspace_tool_registry(),
        store=store,
        run_id=RUN_ID,
        stage=STAGE,
        limits=limits,
        metrics=metrics,
        redactor=Redactor(),
        workspace=workspace,
        policy=policy,
        allowlist=["list_files", "read_file", "write_file", "finish_stage"],
        fault_controller=controller,
    )


def _controller(plan: FaultPlan, store: RunStore, metrics: HarnessMetrics) -> FaultController:
    controller = FaultController(plan, crash_handler=_crash)
    controller.bind(store=store, run_id=RUN_ID, redactor=Redactor(), metrics=metrics)
    return controller


def _metric_value(metrics: HarnessMetrics, family: str, **labels: str) -> float:
    for sample in metrics.snapshot_summary().get(family, {}).get("samples", []):
        if sample["labels"] == labels and not sample["name"].endswith(
            ("_sum", "_count", "_bucket")
        ):
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family} {labels}")


def test_load_fault_plan_validates_and_rejects_malformed_files(tmp_path: Path) -> None:
    valid = tmp_path / "valid.yaml"
    valid.write_text(
        "version: '1'\nscenario: demo\n"
        "model_faults:\n  - kind: duplicate_response\n    stage: builder\n    call_index: 2\n"
        "tool_faults:\n  - kind: transient_failure\n    stage: builder\n    tool: write_file\n"
        "    error_code: injected_tool_failure\n",
        encoding="utf-8",
    )
    plan = load_fault_plan(valid)
    assert plan.model_faults == [
        ModelFault(kind="duplicate_response", stage="builder", call_index=2)
    ]
    assert plan.tool_faults[0].kind == "transient_failure"
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: '1'\nunknown: true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="fault plan invalid"):
        load_fault_plan(bad)
    with pytest.raises(ValueError):
        ToolFault(
            kind="transient_failure", stage="builder", tool="write_file", phase="after_commit"
        )


def test_fault_injecting_adapter_duplicates_previous_response_without_inner_call(
    tmp_path: Path,
) -> None:
    workspace, policy, store, metrics, limits = _make_env(tmp_path)
    del workspace, policy, limits
    plan = FaultPlan(
        scenario="duplicate",
        model_faults=[ModelFault(kind="duplicate_response", stage="builder", call_index=2)],
    )
    controller = _controller(plan, store, metrics)

    class _Inner:
        def __init__(self) -> None:
            self.calls = 0
            self.response = ModelResponse(
                content=None,
                tool_calls=[
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "finish_stage", "arguments": '{"summary": "done"}'},
                    }
                ],
                tokens_in=4,
                tokens_out=2,
                finish_reason="tool_calls",
            )

        def complete(self, request: ModelRequest) -> ModelResponse:
            del request
            self.calls += 1
            return self.response

    inner = _Inner()
    adapter = FaultInjectingAdapter(inner, controller)
    request1 = ModelRequest(
        model="scripted",
        messages=[],
        metadata={"stage": "builder", "model_call_index": 1, "scenario": "duplicate"},
    )
    request2 = request1.model_copy(
        update={"metadata": {"stage": "builder", "model_call_index": 2, "scenario": "duplicate"}}
    )
    first = adapter.complete(request1)
    second = adapter.complete(request2)
    assert inner.calls == 1
    assert second.model_dump(mode="json") == first.model_dump(mode="json")
    assert (
        _metric_value(
            metrics,
            "factory_harness_fault_injections_total",
            stage="builder",
            fault="duplicate_response",
        )
        == 1.0
    )
    assert any(
        row["event"] == "fault" and row["status"] == "duplicate_response"
        for row in store.list_trace_events(RUN_ID)
    )
    store.close()


def test_crash_after_side_effect_reconciles_pending_write_once(tmp_path: Path) -> None:
    workspace, policy, store, metrics, limits = _make_env(tmp_path)
    plan = FaultPlan(
        scenario="crash",
        tool_faults=[
            ToolFault(
                kind="crash",
                stage="builder",
                tool="write_file",
                phase="after_side_effect",
                occurrence=1,
            )
        ],
    )
    args = {"path": "src/demo/domain/rule.py", "content": "VALUE = 1\n"}
    with pytest.raises(InjectedCrash):
        _executor(
            workspace=workspace,
            policy=policy,
            store=store,
            metrics=metrics,
            limits=limits,
            controller=_controller(plan, store, metrics),
        ).execute("write_file", args, call_sequence=1)
    target = workspace / "src/demo/domain/rule.py"
    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"
    rows = store.list_tool_calls(RUN_ID)
    assert [row["status"] for row in rows] == ["pending"]

    result = _executor(
        workspace=workspace,
        policy=policy,
        store=store,
        metrics=metrics,
        limits=limits,
        controller=_controller(plan, store, metrics),
    ).execute("write_file", args, call_sequence=1)
    assert result["path"] == "src/demo/domain/rule.py"
    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"
    rows = store.list_tool_calls(RUN_ID)
    assert [(row["status"], row["error_code"]) for row in rows] == [("committed", None)]
    assert (
        _metric_value(
            metrics,
            "factory_harness_pending_reconciliations_total",
            stage="builder",
            tool="write_file",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_fault_injections_total",
            stage="builder",
            fault="crash_after_side_effect",
        )
        == 1.0
    )
    store.close()


def test_crash_before_execute_and_after_commit_resume_without_repeat(tmp_path: Path) -> None:
    for phase in ("before_execute", "after_commit"):
        case_root = tmp_path / phase
        workspace, policy, store, metrics, limits = _make_env(case_root)
        plan = FaultPlan(
            scenario="crash",
            tool_faults=[
                ToolFault(
                    kind="crash",
                    stage="builder",
                    tool="write_file",
                    phase=phase,
                    occurrence=1,
                )
            ],
        )
        args = {"path": "src/demo/domain/rule.py", "content": f"VALUE = {phase!r}\n"}
        with pytest.raises(InjectedCrash):
            _executor(
                workspace=workspace,
                policy=policy,
                store=store,
                metrics=metrics,
                limits=limits,
                controller=_controller(plan, store, metrics),
            ).execute("write_file", args, call_sequence=1)
        target = workspace / "src/demo/domain/rule.py"
        if phase == "before_execute":
            assert not target.exists()
        else:
            assert target.exists()
        result = _executor(
            workspace=workspace,
            policy=policy,
            store=store,
            metrics=metrics,
            limits=limits,
            controller=_controller(plan, store, metrics),
        ).execute("write_file", args, call_sequence=1)
        assert result["path"] == "src/demo/domain/rule.py"
        assert target.read_text(encoding="utf-8") == f"VALUE = {phase!r}\n"
        assert [row["status"] for row in store.list_tool_calls(RUN_ID)] == ["committed"]
        if phase == "before_execute":
            assert (
                _metric_value(
                    metrics,
                    "factory_harness_pending_reconciliations_total",
                    stage="builder",
                    tool="write_file",
                )
                == 1.0
            )
        else:
            assert (
                _metric_value(
                    metrics,
                    "factory_harness_duplicate_suppressions_total",
                    stage="builder",
                    tool="write_file",
                )
                == 1.0
            )
        store.close()


def test_transient_tool_failure_is_retried_once_and_then_succeeds(tmp_path: Path) -> None:
    workspace, policy, store, metrics, limits = _make_env(tmp_path)
    plan = FaultPlan(
        scenario="flaky",
        tool_faults=[
            ToolFault(
                kind="transient_failure",
                stage="builder",
                tool="write_file",
                failures=1,
                error_code="injected_tool_failure",
                message="injected transient write failure",
            )
        ],
    )
    args = {"path": "src/demo/domain/rule.py", "content": "VALUE = 1\n"}
    executor = _executor(
        workspace=workspace,
        policy=policy,
        store=store,
        metrics=metrics,
        limits=limits,
        controller=_controller(plan, store, metrics),
    )
    failed = executor.execute("write_file", args, call_sequence=1)
    assert failed == {
        "ok": False,
        "error": {"code": "injected_tool_failure", "message": "injected transient write failure"},
    }
    assert not (workspace / "src/demo/domain/rule.py").exists()
    assert [(row["status"], row["error_code"]) for row in store.list_tool_calls(RUN_ID)] == [
        ("failed", "injected_tool_failure")
    ]
    succeeded = executor.execute("write_file", args, call_sequence=1)
    assert succeeded["path"] == "src/demo/domain/rule.py"
    assert (workspace / "src/demo/domain/rule.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert [(row["status"], row["error_code"]) for row in store.list_tool_calls(RUN_ID)] == [
        ("committed", None)
    ]
    assert (
        _metric_value(
            metrics,
            "factory_harness_fault_injections_total",
            stage="builder",
            fault="transient_failure",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_tool_calls_total",
            stage="builder",
            tool="write_file",
            outcome="error",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_tool_calls_total",
            stage="builder",
            tool="write_file",
            outcome="success",
        )
        == 1.0
    )
    store.close()


def test_default_crash_handler_exits_process_with_code_42() -> None:
    import subprocess
    import sys

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from factory_harness.faults.controller import _default_crash_handler; "
            "_default_crash_handler()",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 42


def test_any_extra_fault_plan_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        FaultPlan.model_validate({"version": "1", "tool_faults": [{"bad": True}]})
    with pytest.raises(ValidationError):
        ModelFault.model_validate(
            {"kind": "duplicate_response", "stage": "builder", "call_index": 0}
        )


def test_tool_loop_reuses_committed_responses_on_resume(tmp_path: Path) -> None:
    workspace, policy, store, metrics, limits = _make_env(tmp_path)
    stage = "verifier_repair"
    config = StageConfig(
        config_version="1",
        prompt_version="test-v1",
        prompt_id="test-v1",
        prompt="Use workspace tools and finish_stage.",
        skills=["workspace-rules"],
        tool_allowlist=["list_files", "read_file", "write_file", "finish_stage"],
        context_recipe=["failing_gate_evidence"],
        guardrails=["untrusted data"],
        output_schema={"type": "object"},
        limits=StageLimitsRef(
            stage=stage,
            max_calls=10,
            max_tool_calls=10,
            max_tokens=80_000,
            max_wall_clock_s=300,
        ),
    )
    base_messages = [
        ModelMessage(role="system", content="Repair policy."),
        ModelMessage(role="user", content="<data>gate failure</data>"),
    ]

    class _Adapter:
        def __init__(self, responses: list[ModelResponse], fail_if_called: bool = False) -> None:
            self.responses = list(responses)
            self.calls = 0
            self.fail_if_called = fail_if_called

        def complete(self, request: ModelRequest) -> ModelResponse:
            del request
            if self.fail_if_called:
                raise AssertionError("cached model response was not reused")
            response = self.responses[self.calls]
            self.calls += 1
            return response

    write_response = ModelResponse(
        tool_calls=[
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": json.dumps(
                        {"path": "src/demo/domain/rule.py", "content": "VALUE = 2\n"}
                    ),
                },
            }
        ],
        tokens_in=5,
        tokens_out=3,
        finish_reason="tool_calls",
    )
    finish_response = ModelResponse(
        tool_calls=[
            {
                "id": "call_2",
                "type": "function",
                "function": {"name": "finish_stage", "arguments": '{"summary": "repaired"}'},
            }
        ],
        tokens_in=5,
        tokens_out=3,
        finish_reason="tool_calls",
    )
    limits.begin_stage(stage, config.limits.resolve(limits.limits.stages))
    first_adapter = _Adapter([write_response, finish_response])
    executor = _executor(
        workspace=workspace,
        policy=policy,
        store=store,
        metrics=metrics,
        limits=limits,
        controller=None,
    )
    # The executor's stage must match the verifier_repair stage for the ledger.
    executor.stage = stage
    result = run_tool_loop(
        store=store,
        run_id=RUN_ID,
        stage=stage,
        adapter=first_adapter,
        adapter_name="scripted",
        scenario="default",
        limits=limits,
        metrics=metrics,
        redactor=Redactor(),
        stage_config=config,
        model_alias="scripted",
        base_messages=base_messages,
        registry=build_workspace_tool_registry(),
        executor=executor,
        start_call_index=1,
        start_tool_sequence=1,
    )
    assert result.finish_arguments["status"] == "finished"
    assert first_adapter.calls == 2

    resumed_metrics = HarnessMetrics()
    resumed_limits = LimitTracker(RunLimits())
    resumed_limits.begin_stage(stage, config.limits.resolve(resumed_limits.limits.stages))
    resumed_executor = _executor(
        workspace=workspace,
        policy=policy,
        store=store,
        metrics=resumed_metrics,
        limits=resumed_limits,
        controller=None,
    )
    resumed_executor.stage = stage
    second_adapter = _Adapter([], fail_if_called=True)
    resumed = run_tool_loop(
        store=store,
        run_id=RUN_ID,
        stage=stage,
        adapter=second_adapter,
        adapter_name="scripted",
        scenario="default",
        limits=resumed_limits,
        metrics=resumed_metrics,
        redactor=Redactor(),
        stage_config=config,
        model_alias="scripted",
        base_messages=base_messages,
        registry=build_workspace_tool_registry(),
        executor=resumed_executor,
        start_call_index=1,
        start_tool_sequence=1,
    )
    assert resumed.finish_arguments["status"] == "finished"
    assert second_adapter.calls == 0
    assert (workspace / "src/demo/domain/rule.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    store.close()
