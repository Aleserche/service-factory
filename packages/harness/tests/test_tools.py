from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from factory_harness.context import apply_context_budget, estimate_messages_tokens
from factory_harness.digests import canonical_sha256, sha256_bytes
from factory_harness.limits import LimitExceeded, LimitTracker, RunLimits
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import ModelMessage
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.tools import (
    PROTECTED_MANIFEST_REL,
    FileDigest,
    ProtectedFileViolation,
    ToolContext,
    ToolExecutor,
    ToolInputError,
    ToolNotAllowedError,
    WorkspacePolicy,
    build_workspace_tool_registry,
    load_workspace_policy,
    verify_protected_files,
)

RUN_ID = "20261226T120000Z-demo-a1b2c3"
STAGE = "builder"


def _make_workspace(tmp_path: Path) -> tuple[Path, WorkspacePolicy]:
    workspace = tmp_path / RUN_ID / "workspace" / "demo"
    (workspace / "src" / "demo" / "domain").mkdir(parents=True)
    (workspace / "src" / "demo" / "application" / "use_cases").mkdir(parents=True)
    (workspace / "tests" / "unit").mkdir(parents=True)
    readme = workspace / "README.md"
    readme.write_text("# Protected\n", encoding="utf-8")
    contracts = workspace / "src" / "demo" / "application" / "contracts.py"
    contracts.write_text("PROTECTED = True\n", encoding="utf-8")
    protected = sorted(
        [
            ("README.md", sha256_bytes(readme.read_bytes())),
            (
                "src/demo/application/contracts.py",
                sha256_bytes(contracts.read_bytes()),
            ),
        ]
    )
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
        protected_files=[FileDigest(path=path, sha256=digest) for path, digest in protected],
    )
    policy_path = workspace / PROTECTED_MANIFEST_REL
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_path.write_text(
        json.dumps(policy.model_dump(mode="json"), sort_keys=True), encoding="utf-8"
    )
    return workspace, load_workspace_policy(workspace)


def _env(tmp_path: Path) -> tuple[Path, RunStore, WorkspacePolicy, HarnessMetrics, LimitTracker]:
    workspace, policy = _make_workspace(tmp_path)
    store = RunStore(tmp_path / RUN_ID / "state.sqlite3")
    store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
    metrics = HarnessMetrics()
    limits = LimitTracker(RunLimits())
    limits.begin_stage(STAGE)
    return workspace, store, policy, metrics, limits


def _executor(
    workspace: Path,
    policy: WorkspacePolicy,
    store: RunStore,
    metrics: HarnessMetrics,
    limits: LimitTracker,
    *,
    allowlist: list[str] | None = None,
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
        allowlist=allowlist or ["list_files", "read_file", "write_file", "finish_stage"],
    )


def test_workspace_tool_registry_declares_contract_and_no_forbidden_tools() -> None:
    registry = build_workspace_tool_registry()
    assert set(registry.names()) == {"list_files", "read_file", "write_file", "finish_stage"}
    write_spec = registry.get("write_file")
    assert write_spec.side_effect_class == "side_effectful"
    assert write_spec.idempotency_required is True
    assert write_spec.reconcile_required is True
    assert write_spec.allowed_stages == frozenset({"builder", "verifier_repair"})
    assert write_spec.input_schema["type"] == "object"
    for name in ("list_files", "read_file", "finish_stage"):
        spec = registry.get(name)
        assert spec.side_effect_class == "read_only"
        assert spec.idempotency_required is False
        assert spec.reconcile_required is False
    forbidden = ("shell", "exec", "network", "kafka", "kubernetes", "deploy")
    for name in registry.names():
        lowered = name.lower()
        assert all(token not in lowered for token in forbidden)
    schemas = registry.openai_schemas_for_stage(
        "builder", ["list_files", "read_file", "write_file", "finish_stage"]
    )
    assert {schema["function"]["name"] for schema in schemas} == set(registry.names())
    with pytest.raises(ToolNotAllowedError):
        registry.openai_schemas_for_stage("builder", ["shell"])
    with pytest.raises(ToolNotAllowedError):
        registry.spec_for_stage("write_file", "spec_gate")


def test_registry_validates_allowlist_and_input_schema() -> None:
    registry = build_workspace_tool_registry()
    spec = registry.validate_call(
        stage="builder",
        allowlist=["read_file"],
        name="read_file",
        arguments={"path": "README.md"},
    )
    assert spec.name == "read_file"
    with pytest.raises(ToolNotAllowedError):
        registry.validate_call(
            stage="builder",
            allowlist=["list_files"],
            name="read_file",
            arguments={"path": "README.md"},
        )
    with pytest.raises(ToolInputError):
        registry.validate_call(
            stage="builder",
            allowlist=["read_file"],
            name="read_file",
            arguments={"unexpected": True},
        )
    with pytest.raises(ToolInputError):
        registry.validate_call(
            stage="builder",
            allowlist=["write_file"],
            name="write_file",
            arguments={"path": "src/demo/domain/x.py"},
        )


def test_tool_executor_success_ledger_trace_and_metrics(tmp_path: Path) -> None:
    workspace, store, policy, metrics, limits = _env(tmp_path)
    try:
        executor = _executor(workspace, policy, store, metrics, limits)
        listed = executor.execute("list_files", {}, call_sequence=1)
        assert "README.md" in listed["files"]
        assert "src/demo/application/contracts.py" in listed["files"]
        assert all(".factory" not in item for item in listed["files"])
        read = executor.execute(
            "read_file", {"path": "src/demo/application/contracts.py"}, call_sequence=2
        )
        assert read["content"] == "PROTECTED = True\n"
        written = executor.execute(
            "write_file",
            {
                "path": "src/demo/domain/rule.py",
                "content": "VALUE = 1\n",
            },
            call_sequence=3,
        )
        assert written["path"] == "src/demo/domain/rule.py"
        assert written["sha256"] == sha256_bytes(b"VALUE = 1\n")
        assert (workspace / "src/demo/domain/rule.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        finished = executor.execute("finish_stage", {"summary": "done"}, call_sequence=4)
        assert finished == {"status": "finished", "summary": "done"}

        rows = store.list_tool_calls(RUN_ID)
        assert [row["tool_name"] for row in rows] == [
            "list_files",
            "read_file",
            "write_file",
            "finish_stage",
        ]
        assert [row["status"] for row in rows] == ["committed"] * 4
        assert all(row["idempotency_key"].startswith("sha256:") for row in rows)
        assert all(row["action_key"].startswith("sha256:") for row in rows)
        assert all(row["input_digest"].startswith("sha256:") for row in rows)
        assert json.loads(rows[2]["result_json"])["path"] == "src/demo/domain/rule.py"

        trace = store.list_trace_events(RUN_ID)
        assert [row["event"] for row in trace].count("tool_call") == 4
        assert [row["event"] for row in trace].count("tool_result") == 4
        assert all(row["status"] in {"ok", "pending"} for row in trace)
        tool_call_rows = [row for row in trace if row["event"] == "tool_call"]
        assert all(row["tool"] and row["idempotency_key"] for row in tool_call_rows)

        summary = metrics.snapshot_summary()
        assert summary["factory_harness_tool_calls_total"]["samples"]
        assert any(
            sample["labels"] == {"stage": "builder", "tool": "write_file", "outcome": "success"}
            and sample["value"] == 1.0
            for sample in summary["factory_harness_tool_calls_total"]["samples"]
        )
    finally:
        store.close()


def test_tool_executor_rejects_unknown_tool_and_invalid_write_input(tmp_path: Path) -> None:
    workspace, store, policy, metrics, limits = _env(tmp_path)
    try:
        executor = _executor(workspace, policy, store, metrics, limits)
        unknown = executor.execute("shell", {"command": "rm -rf /"}, call_sequence=1)
        assert unknown["ok"] is False
        assert unknown["error"]["code"] == "tool_not_allowed"
        invalid = executor.execute(
            "write_file", {"path": "tests/unit/test_bad.py"}, call_sequence=2
        )
        assert invalid["ok"] is False
        assert invalid["error"]["code"] == "tool_input_invalid"
        rows = store.list_tool_calls(RUN_ID)
        assert [(row["tool_name"], row["status"], row["error_code"]) for row in rows] == [
            ("shell", "failed", "tool_not_allowed"),
            ("write_file", "failed", "tool_input_invalid"),
        ]
        assert not (workspace / "tests/unit/test_bad.py").exists()
    finally:
        store.close()


def test_tool_executor_confinement_rejections_leave_workspace_unchanged(tmp_path: Path) -> None:
    workspace, store, policy, metrics, limits = _env(tmp_path)
    try:
        executor = _executor(workspace, policy, store, metrics, limits)
        outside = tmp_path / "outside.txt"
        outside.write_text("outside\n", encoding="utf-8")
        symlink_file = workspace / "src" / "demo" / "domain" / "link.py"
        symlink_file.symlink_to(outside)
        symlink_dir = workspace / "src" / "demo" / "domain" / "escape"
        symlink_dir.symlink_to(tmp_path)

        attempts: list[tuple[str, dict[str, Any]]] = [
            ("write_file", {"path": str(workspace / "src/demo/domain/abs.py"), "content": "x"}),
            ("write_file", {"path": "../outside.txt", "content": "changed"}),
            ("write_file", {"path": "src/demo/domain/link.py", "content": "changed"}),
            ("write_file", {"path": "src/demo/domain/escape/evil.py", "content": "evil"}),
            ("write_file", {"path": "notes.txt", "content": "not writable"}),
            ("write_file", {"path": "src/demo/adapters/new.py", "content": "not writable"}),
            ("read_file", {"path": "../outside.txt"}),
            ("read_file", {"path": "src/demo/domain/link.py"}),
            ("list_files", {"path": ".."}),
        ]
        for sequence, (tool, arguments) in enumerate(attempts, start=1):
            result = executor.execute(tool, arguments, call_sequence=sequence)
            assert result["ok"] is False, (tool, arguments)
            assert result["error"]["code"] == "path_rejected", (tool, arguments)
        finished = executor.execute("finish_stage", {"summary": "done"}, call_sequence=99)
        assert finished["status"] == "finished"

        assert outside.read_text(encoding="utf-8") == "outside\n"
        assert (workspace / "README.md").read_text(encoding="utf-8") == "# Protected\n"
        assert not (workspace / "notes.txt").exists()
        assert not (workspace / "src/demo/adapters/new.py").exists()
        rows = store.list_tool_calls(RUN_ID)
        rejected = [row for row in rows if row["status"] == "failed"]
        assert len(rejected) == len(attempts)
        assert all(row["error_code"] == "path_rejected" for row in rejected)
        for row in rejected:
            assert str(row["created_at"]).endswith("Z")
            assert str(row["updated_at"]).endswith("Z")
    finally:
        store.close()


def test_tool_executor_protected_write_is_fatal_and_integrity_check_detects_tamper(
    tmp_path: Path,
) -> None:
    workspace, store, policy, metrics, limits = _env(tmp_path)
    try:
        executor = _executor(workspace, policy, store, metrics, limits)
        with pytest.raises(ProtectedFileViolation):
            executor.execute(
                "write_file", {"path": "README.md", "content": "tampered"}, call_sequence=1
            )
        assert (workspace / "README.md").read_text(encoding="utf-8") == "# Protected\n"
        rows = store.list_tool_calls(RUN_ID)
        assert len(rows) == 1
        assert rows[0]["status"] == "failed"
        assert rows[0]["error_code"] == "protected_file_violation"

        [row] = [row for row in store.list_trace_events(RUN_ID) if row["event"] == "tool_result"]
        assert row["status"] == "error"
        assert row["error_code"] == "protected_file_violation"

        verify_protected_files(workspace, policy)
        (workspace / "README.md").write_text("tampered", encoding="utf-8")
        with pytest.raises(ProtectedFileViolation, match="README.md"):
            verify_protected_files(workspace, policy)
    finally:
        store.close()


def test_duplicate_write_is_suppressed_and_pending_write_reconciles(tmp_path: Path) -> None:
    workspace, store, policy, metrics, limits = _env(tmp_path)
    try:
        executor = _executor(workspace, policy, store, metrics, limits)
        arguments = {"path": "tests/unit/test_rule.py", "content": "def test_ok(): pass\n"}
        first = executor.execute("write_file", arguments, call_sequence=1)
        target = workspace / "tests/unit/test_rule.py"
        target.unlink()
        duplicate = executor.execute("write_file", arguments, call_sequence=2)
        assert duplicate == first
        assert not target.exists()
        rows = store.list_tool_calls(RUN_ID)
        assert len(rows) == 1
        summary = metrics.snapshot_summary()
        assert any(
            sample["labels"] == {"stage": "builder", "tool": "write_file"}
            and sample["value"] == 1.0
            for sample in summary["factory_harness_duplicate_suppressions_total"]["samples"]
        )

        different = executor.execute(
            "write_file",
            {"path": "tests/unit/test_rule.py", "content": "def test_other(): pass\n"},
            call_sequence=3,
        )
        assert different["path"] == "tests/unit/test_rule.py"
        assert target.read_text(encoding="utf-8") == "def test_other(): pass\n"
        assert len(store.list_tool_calls(RUN_ID)) == 2

        pending_args = {"path": "src/demo/domain/pending.py", "content": "PENDING = 1\n"}
        action_key = canonical_sha256({"tool": "write_file", "arguments": pending_args})
        idempotency_key = canonical_sha256([RUN_ID, STAGE, "write_file", action_key])
        pending_target = workspace / "src/demo/domain/pending.py"
        pending_target.write_text("PENDING = 1\n", encoding="utf-8")
        store.start_tool_call(
            RUN_ID,
            STAGE,
            "write_file",
            action_key,
            idempotency_key,
            canonical_sha256({"tool": "write_file", "arguments": pending_args}),
        )
        reconciled = executor.execute("write_file", pending_args, call_sequence=4)
        assert reconciled["path"] == "src/demo/domain/pending.py"
        pending_row = store.get_tool_call_by_idempotency_key(RUN_ID, idempotency_key)
        assert pending_row is not None and pending_row["status"] == "committed"
        summary = metrics.snapshot_summary()
        assert any(
            sample["labels"] == {"stage": "builder", "tool": "write_file"}
            and sample["value"] == 1.0
            for sample in summary["factory_harness_pending_reconciliations_total"]["samples"]
        )
    finally:
        store.close()


def test_write_file_rejects_internal_metadata_even_with_broad_glob(tmp_path: Path) -> None:
    workspace, store, policy, metrics, limits = _env(tmp_path)
    try:
        broadened = policy.model_copy(
            update={"writable_globs": [".factory/**", *policy.writable_globs]}
        )
        manifest_path = workspace / ".factory" / "protected_manifest.json"
        original = manifest_path.read_bytes()
        executor = _executor(
            workspace,
            broadened,
            store,
            metrics,
            limits,
        )
        result = executor.execute(
            "write_file",
            {"path": ".factory/protected_manifest.json", "content": "{}"},
            call_sequence=1,
        )
        assert result["ok"] is False
        assert result["error"]["code"] == "path_rejected"
        assert manifest_path.read_bytes() == original
        rows_written = store.list_tool_calls(RUN_ID)
        assert rows_written[0]["status"] == "failed"
        assert rows_written[0]["error_code"] == "path_rejected"
    finally:
        store.close()


def test_tool_executor_enforces_tool_call_limit(tmp_path: Path) -> None:
    workspace, policy = _make_workspace(tmp_path)
    store = RunStore(tmp_path / RUN_ID / "state.sqlite3")
    store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
    try:
        metrics = HarnessMetrics()
        limits = LimitTracker(RunLimits(max_tool_calls=1))
        limits.begin_stage(STAGE)
        executor = _executor(workspace, policy, store, metrics, limits)
        executor.execute("list_files", {}, call_sequence=1)
        with pytest.raises(LimitExceeded) as exc:
            executor.execute("list_files", {}, call_sequence=2)
        assert exc.value.limit_name == "tool_calls"
        assert len(store.list_tool_calls(RUN_ID)) == 1
    finally:
        store.close()


def test_context_budget_compacts_and_records_metrics() -> None:
    metrics = HarnessMetrics()
    metrics.record_stage_started(STAGE)
    messages = [
        ModelMessage(role="system", content="policy"),
        ModelMessage(role="user", content="x" * 400),
        ModelMessage(role="assistant", content="y" * 400),
        ModelMessage(role="user", content="latest request"),
    ]
    result = apply_context_budget(
        messages,
        available_tokens=60,
        stage=STAGE,
        metrics=metrics,
    )
    assert result.compacted is True
    assert result.selected_tokens <= 60
    assert result.messages[0].content == "policy"
    assert result.messages[-1].content
    summary = metrics.snapshot_summary()
    assert any(
        sample["labels"] == {"stage": "builder", "kind": "selected"} and sample["value"] <= 60
        for sample in summary["factory_harness_context_tokens"]["samples"]
    )
    assert any(
        sample["labels"] == {"stage": "builder", "kind": "available"} and sample["value"] == 60.0
        for sample in summary["factory_harness_context_tokens"]["samples"]
    )
    assert any(
        sample["labels"] == {"stage": "builder"} and sample["value"] == 1.0
        for sample in summary["factory_harness_context_compactions_total"]["samples"]
    )
    assert estimate_messages_tokens(messages) > 60


def test_tool_context_dataclass_is_immutable(tmp_path: Path) -> None:
    workspace, policy = _make_workspace(tmp_path)
    context = ToolContext(
        run_id=RUN_ID,
        stage=STAGE,
        workspace=workspace,
        policy=policy,
        call_sequence=1,
    )
    with pytest.raises(AttributeError):
        context.__setattr__("stage", "other")
