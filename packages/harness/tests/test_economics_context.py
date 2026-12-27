from __future__ import annotations

import json
from pathlib import Path

from factory_harness.context import apply_context_budget
from factory_harness.digests import sha256_bytes
from factory_harness.economics.context_analysis import analyze_request_context
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.loop import run_tool_loop
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import ModelMessage, ModelRequest, ModelResponse
from factory_harness.redaction import Redactor
from factory_harness.stage_config import StageConfig, StageLimitsRef
from factory_harness.state.store import RunStore
from factory_harness.tools import (
    FileDigest,
    ToolExecutor,
    WorkspacePolicy,
    build_workspace_tool_registry,
)

RUN_ID = "20261227T120000Z-context-a1b2c3"


def test_analyze_request_context_splits_categories_and_units() -> None:
    request = ModelRequest(
        messages=[
            ModelMessage(role="system", content="s" * 4),
            ModelMessage(role="user", content="u" * 8),
            ModelMessage(role="assistant", content="a" * 12),
            ModelMessage(role="tool", content="t" * 16, tool_call_id="c1", name="read_file"),
            ModelMessage(role="user", content="f" * 4),
        ],
        tool_schemas=[{}],
    )
    analysis = analyze_request_context(RUN_ID, request)
    assert analysis.component_counts == {
        "system_instructions": 1,
        "tool_definitions": 1,
        "selected_context": 2,
        "conversation_history": 4,
        "tool_results": 4,
    }
    assert analysis.estimated_request_tokens == 12
    assert analysis.estimator == "char_div_4_v1"
    assert len(analysis.units) == 6
    assert all(len(digest) == 64 for digest, _, _ in analysis.units)
    assert sum(tokens for _, _, tokens in analysis.units) == 12
    digest_text = json.dumps(analysis.units)
    assert "ssss" not in digest_text
    assert "tttt" not in digest_text


def test_analyze_request_context_deduplicates_units_by_kind_and_content() -> None:
    request = ModelRequest(
        messages=[
            ModelMessage(role="user", content="same"),
            ModelMessage(role="user", content="same"),
            ModelMessage(role="assistant", content="same"),
            ModelMessage(role="assistant", content="same"),
        ]
    )
    analysis = analyze_request_context(RUN_ID, request)
    assert analysis.component_counts["selected_context"] == 1
    assert analysis.component_counts["conversation_history"] == 3
    assert analysis.estimated_request_tokens == 4
    # Same content in different kinds is distinct; repeated assistant content deduplicates.
    assert len(analysis.units) == 2
    assert sum(tokens for _, _, tokens in analysis.units) == 2
    assert {kind for _, kind, _ in analysis.units} == {
        "selected_context",
        "conversation_history",
    }


def test_context_components_reconcile_with_request_estimate() -> None:
    request = ModelRequest(
        messages=[
            ModelMessage(role="system", content="policy"),
            ModelMessage(role="user", content="task"),
            ModelMessage(
                role="assistant",
                content="",
                tool_calls=[{"id": "c1", "type": "function", "function": {"name": "list_files"}}],
            ),
            ModelMessage(role="tool", content='{"files":[]}', tool_call_id="c1", name="list_files"),
        ],
        tool_schemas=[
            {"type": "function", "function": {"name": "list_files"}},
            {"type": "function", "function": {"name": "finish_stage"}},
        ],
    )
    analysis = analyze_request_context(RUN_ID, request)
    assert sum(analysis.component_counts.values()) == analysis.estimated_request_tokens
    assert sum(tokens for _, _, tokens in analysis.units) == analysis.estimated_request_tokens


def test_compaction_result_reports_original_and_saved_tokens() -> None:
    metrics = HarnessMetrics()
    messages = [
        ModelMessage(role="system", content="policy"),
        ModelMessage(role="user", content="x" * 400),
    ]
    compacted = apply_context_budget(
        messages, available_tokens=20, stage="builder", metrics=metrics
    )
    assert compacted.compacted is True
    assert compacted.original_tokens == 101
    assert compacted.selected_tokens <= 20
    assert compacted.saved_tokens == compacted.original_tokens - compacted.selected_tokens

    untouched = apply_context_budget(
        messages, available_tokens=5000, stage="builder", metrics=metrics
    )
    assert untouched.compacted is False
    assert untouched.original_tokens == untouched.selected_tokens
    assert untouched.saved_tokens == 0


def test_tool_loop_records_compaction_event_once(tmp_path: Path) -> None:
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
        writable_globs=["src/demo/domain/**", "tests/unit/**"],
        protected_files=[FileDigest(path="README.md", sha256=sha256_bytes(readme.read_bytes()))],
    )
    manifest = workspace / ".factory" / "protected_manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(policy.model_dump_json(), encoding="utf-8")

    store = RunStore(tmp_path / RUN_ID / "state.sqlite3")
    try:
        store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
        metrics = HarnessMetrics()
        metrics.record_stage_started("builder")
        limits = LimitTracker(RunLimits(max_iterations=20, max_tool_calls=20, max_tokens=200_000))
        stage_config = StageConfig(
            config_version="1",
            prompt_version="test-v1",
            prompt_id="test-v1",
            prompt="Use workspace tools.",
            skills=["workspace-rules"],
            tool_allowlist=["list_files", "read_file", "write_file", "finish_stage"],
            context_recipe=["plan"],
            guardrails=["no protected edits"],
            output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
            limits=StageLimitsRef(
                stage="builder",
                max_calls=10,
                max_tool_calls=10,
                max_tokens=30,
                max_wall_clock_s=600,
            ),
        )
        limits.begin_stage("builder", stage_config.limits.resolve(limits.limits.stages))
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

        class _Adapter:
            def complete(self, request: ModelRequest) -> ModelResponse:
                del request
                return ModelResponse(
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
                )

        run_tool_loop(
            store=store,
            run_id=RUN_ID,
            stage="builder",
            adapter=_Adapter(),
            adapter_name="scripted",
            scenario="default",
            limits=limits,
            metrics=metrics,
            redactor=Redactor(),
            stage_config=stage_config,
            model_alias="scripted",
            base_messages=[
                ModelMessage(role="system", content="policy"),
                ModelMessage(role="user", content="x" * 400),
            ],
            registry=registry,
            executor=executor,
        )

        events = store.list_context_compaction_events(RUN_ID)
        assert len(events) == 1
        assert events[0]["stage"] == "builder"
        assert events[0]["model_call_index"] == 1
        assert events[0]["saved_tokens"] > 0
    finally:
        store.close()
