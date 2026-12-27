from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from factory_harness.digests import sha256_bytes
from factory_harness.model import ModelRequest, ModelResponse, ScriptedAdapter
from factory_harness.state.store import RunStore
from factory_harness.trace import TRACE_FIELDS
from factory_harness.version import FACTORY_VERSION
from prometheus_client.parser import text_string_to_metric_families
from service_factory import config as config_module
from service_factory.approvals import ApprovalArtifact, compute_run_digests
from service_factory.cli import main
from service_factory.config import FactoryConfig
from service_factory.pipeline import stages
from service_factory.release.scope import target_scope_digest

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
PINGPONG_SPEC_DIGEST = "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8"
LOCAL_SCOPE_DIGEST = target_scope_digest(FactoryConfig())
_ENV_KEYS = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
    "FACTORY_RUNS_DIR",
    "FACTORY_SCRIPTED_FIXTURES_DIR",
    "FACTORY_TARGET",
)
_TABLES = (
    "runs",
    "checkpoints",
    "model_calls",
    "tool_calls",
    "artifacts",
    "approvals",
    "gate_evidence",
    "trace_events",
)
_FORBIDDEN_PROM_TEXT = (
    "pingpong",
    "specs/pingpong",
    "spec.yaml",
    "pingpong.pongs.v1",
    "publish_pong",
)
_PAUSE_ARTIFACTS = sorted(
    [
        "spec_gate/validation_verdict.json",
        "spec_gate/normalized_spec.json",
        "planner/plan.json",
        "planner/dod_preview.json",
    ]
)


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def _configure_scripted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv(
        "FACTORY_SCRIPTED_FIXTURES_DIR",
        str(REPO_ROOT / "fixtures" / "scripted"),
    )
    return runs_dir


def _connect(run_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(run_dir / "state.sqlite3")
    conn.row_factory = sqlite3.Row
    return conn


def _rows(conn: sqlite3.Connection, query: str, params: tuple[Any, ...] = ()) -> list[dict]:
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def _pause_new_run(
    runs_dir: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, str]:
    code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()
    assert code == 0, captured
    run_id = ""
    for line in captured.out.splitlines():
        if line.startswith("run_id: "):
            run_id = line.split(": ", 1)[1]
    assert run_id
    return runs_dir / run_id, run_id


def _artifact_relpaths(run_dir: Path) -> list[str]:
    artifacts_dir = run_dir / "artifacts"
    return sorted(
        str(path.relative_to(artifacts_dir)).replace(os.sep, "/")
        for path in artifacts_dir.rglob("*")
        if path.is_file()
    )


def _state_snapshot(run_dir: Path) -> dict[str, Any]:
    conn = _connect(run_dir)
    try:
        tables = {}
        for table in _TABLES:
            tables[table] = _rows(conn, f"SELECT * FROM {table} ORDER BY rowid")
    finally:
        conn.close()
    return {
        "tables": tables,
        "metrics_json": (run_dir / "metrics.json").read_bytes(),
        "metrics_prom": (run_dir / "metrics.prom").read_bytes(),
        "trace": (run_dir / "trace.jsonl").read_bytes(),
    }


def _metric_value(metrics_doc: dict[str, Any], family: str, **labels: str) -> float:
    for sample in metrics_doc["harness_metrics"][family]["samples"]:
        if sample["labels"] == labels:
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family} {labels}")


def _parsed_families(prom_text: str) -> dict[str, list[dict[str, Any]]]:
    families: dict[str, list[dict[str, Any]]] = {}
    for family in text_string_to_metric_families(prom_text):
        name = f"{family.name}_total" if family.type == "counter" else family.name
        families[name] = [
            {"name": sample.name, "labels": dict(sample.labels), "value": sample.value}
            for sample in family.samples
        ]
    return families


def _assert_bounded_prom_labels(prom_text: str) -> None:
    allowed_keys = {
        "stage",
        "outcome",
        "adapter",
        "direction",
        "kind",
        "limit",
        "status",
        "mode",
        "decision",
        "le",
    }
    for family in text_string_to_metric_families(prom_text):
        for sample in family.samples:
            for key, value in sample.labels.items():
                assert key in allowed_keys, (family.name, key, value)
                if key == "le":
                    assert value == "+Inf" or re.fullmatch(r"[0-9.]+", value)
                else:
                    assert re.fullmatch(r"[a-z_]+", value), (family.name, key, value)


def _assert_no_run_content_in_prom(prom_text: str, run_id: str) -> None:
    for forbidden in (run_id, *_FORBIDDEN_PROM_TEXT):
        assert forbidden not in prom_text


def _approval_rows(run_dir: Path, run_id: str) -> list[dict[str, Any]]:
    conn = _connect(run_dir)
    try:
        return _rows(conn, "SELECT * FROM approvals WHERE run_id = ? ORDER BY id", (run_id,))
    finally:
        conn.close()


def _write_replay_artifact(
    path: Path,
    run_dir: Path,
    run_id: str,
    *,
    approver: str = "replay-bot",
    note: str = "pre-recorded approval",
    decided_at: str | None = None,
    **overrides: Any,
) -> str:
    with RunStore(run_dir / "state.sqlite3") as store:
        digests = compute_run_digests(store, run_dir, run_id)
    values: dict[str, Any] = {
        "schema_version": "2",
        "target_scope_digest": LOCAL_SCOPE_DIGEST,
        "decision": "yes",
        **digests.model_dump(mode="json"),
        "approver": approver,
        "decided_at": decided_at or "2026-12-26T12:00:00Z",
        "note": note,
    }
    values.update(overrides)
    artifact = ApprovalArtifact.model_validate(values)
    raw = (artifact.model_dump_json(indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return sha256_bytes(raw)


def test_cli_run_pause_is_non_llm_human_gate_and_emits_pause_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    inner = ScriptedAdapter(REPO_ROOT / "fixtures" / "scripted")

    class _SpyAdapter:
        def __init__(self, wrapped: ScriptedAdapter) -> None:
            self.wrapped = wrapped
            self.stages: list[str] = []

        def complete(self, request: ModelRequest) -> ModelResponse:
            self.stages.append(str(request.metadata.get("stage")))
            return self.wrapped.complete(request)

    spy = _SpyAdapter(inner)
    monkeypatch.setattr(stages, "make_model_adapter", lambda _config: (spy, "scripted"))

    code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert spy.stages == ["spec_gate", "planner"]
    assert "status: paused_for_approval" in captured.out
    assert "next_stage: human_gate" in captured.out
    run_id = next(
        line.split(": ", 1)[1] for line in captured.out.splitlines() if line.startswith("run_id: ")
    )
    run_dir = runs_dir / run_id

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "paused_for_approval"
        assert run["next_stage"] == "human_gate"
        assert run["error_code"] is None
        config_json = json.loads(run["config_json"])
        assert config_json["paused_at"].endswith("Z")

        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        assert [(row["stage"], row["artifact_type"]) for row in artifacts] == [
            ("spec_gate", "validation_verdict"),
            ("spec_gate", "normalized_spec"),
            ("planner", "plan"),
            ("planner", "dod_preview"),
        ]
        assert _artifact_relpaths(run_dir) == _PAUSE_ARTIFACTS

        checkpoints = _rows(conn, "SELECT * FROM checkpoints ORDER BY id")
        assert [(row["stage"], row["model_call_index"]) for row in checkpoints] == [
            ("spec_gate", 1),
            ("planner", 1),
            ("human_gate", 0),
        ]
        assert checkpoints[2]["step"] == "paused_for_approval"
        assert checkpoints[2]["artifact_type"] is None

        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        assert [(row["stage"], row["model_call_index"]) for row in calls] == [
            ("spec_gate", 1),
            ("planner", 1),
        ]
        assert len([row for row in calls if row["stage"] == "human_gate"]) == 0
        assert _rows(conn, "SELECT * FROM approvals") == []
        assert _rows(conn, "SELECT * FROM tool_calls") == []
    finally:
        conn.close()

    assert not (run_dir / "artifacts" / "human_gate" / "approval_record.json").exists()
    assert not (run_dir / "workspace").exists()
    assert not (run_dir / "artifacts" / "builder").exists()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for row in trace_rows:
        assert tuple(row) == TRACE_FIELDS
    human_events = [row for row in trace_rows if row["stage"] == "human_gate"]
    assert {row["event"] for row in human_events} == {
        "stage_started",
        "transition",
        "gate_result",
    }
    assert any(
        row["event"] == "transition" and row["status"] == "paused_for_approval"
        for row in human_events
    )
    assert not any(row["event"].startswith("model_") for row in human_events)

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "paused_for_approval"
    assert metrics_doc["run_id"] == run_id
    assert metrics_doc["harness_metrics"]["factory_harness_runs_total"]["samples"] == []
    assert metrics_doc["harness_metrics"]["factory_harness_run_duration_seconds"]["samples"] == []
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_stage_runs_total",
            stage="human_gate",
            outcome="pass",
        )
        == 1.0
    )
    assert (
        _metric_value(metrics_doc, "factory_harness_checkpoints_total", stage="human_gate") == 1.0
    )
    assert _metric_value(metrics_doc, "factory_harness_human_gate_pause_duration_seconds") == 0.0
    for decision in ("yes", "no"):
        assert (
            _metric_value(
                metrics_doc,
                "factory_harness_human_gate_decisions_total",
                decision=decision,
            )
            == 0.0
        )

    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert "factory_harness_human_gate_pause_duration_seconds" in prom_text
    assert "factory_harness_human_gate_decisions_total" in prom_text
    _assert_bounded_prom_labels(prom_text)
    _assert_no_run_content_in_prom(prom_text, run_id)


def test_cli_approve_records_digest_bound_approval_and_merges_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    pause_metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert pause_metrics["status"] == "paused_for_approval"

    code = main(["approve", run_id, "--by", "Alice", "--note", "ok"])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert run_id in captured.out
    assert "status: approved_pending_builder" in captured.out
    assert "decision: yes" in captured.out

    with RunStore(run_dir / "state.sqlite3") as store:
        digests = compute_run_digests(store, run_dir, run_id)

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "approved_pending_builder"
        assert run["next_stage"] == "builder"
        assert run["error_code"] is None

        approvals = _rows(conn, "SELECT * FROM approvals ORDER BY id")
        assert len(approvals) == 1
        approval = approvals[0]
        assert approval["run_id"] == run_id
        assert approval["decision"] == "yes"
        assert approval["spec_digest"] == digests.spec_digest
        assert approval["plan_digest"] == digests.plan_digest
        assert approval["dod_digest"] == digests.dod_digest
        assert approval["template_manifest_digest"] == digests.template_manifest_digest
        assert approval["spec_digest"] == PINGPONG_SPEC_DIGEST
        assert approval["factory_version"] == FACTORY_VERSION == digests.factory_version
        assert approval["approver"] == "Alice"
        assert approval["decided_at"].endswith("Z")
        assert approval["note"] == "ok"
        assert approval["source_artifact_digest"] is None

        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        assert [(row["stage"], row["artifact_type"]) for row in artifacts] == [
            ("spec_gate", "validation_verdict"),
            ("spec_gate", "normalized_spec"),
            ("planner", "plan"),
            ("planner", "dod_preview"),
            ("human_gate", "approval_record"),
        ]
        approval_artifact = artifacts[-1]
        assert approval_artifact["path"] == "artifacts/human_gate/approval_record.json"
        raw = (run_dir / approval_artifact["path"]).read_bytes()
        assert approval_artifact["sha256"] == sha256_bytes(raw)
        envelope = json.loads(raw.decode("utf-8"))
        assert envelope["run_id"] == run_id
        assert envelope["stage"] == "human_gate"
        assert envelope["artifact_type"] == "approval_record"
        payload = envelope["payload"]
        assert payload["run_id"] == run_id
        assert payload["decision"] == "yes"
        assert payload["spec_digest"] == digests.spec_digest
        assert payload["plan_digest"] == digests.plan_digest
        assert payload["dod_digest"] == digests.dod_digest
        assert payload["template_manifest_digest"] == digests.template_manifest_digest
        assert payload["factory_version"] == FACTORY_VERSION
        assert payload["approver"] == "Alice"
        assert payload["decided_at"] == approval["decided_at"]
        assert payload["note"] == "ok"
        assert payload["source_artifact_digest"] is None
        assert _artifact_relpaths(run_dir) == sorted(
            [*_PAUSE_ARTIFACTS, "human_gate/approval_record.json"]
        )

        checkpoints = _rows(conn, "SELECT * FROM checkpoints ORDER BY id")
        assert [(row["stage"], row["step"], row["artifact_type"]) for row in checkpoints] == [
            ("spec_gate", "stage_result", "validation_verdict"),
            ("planner", "stage_result", "plan"),
            ("human_gate", "paused_for_approval", None),
            ("human_gate", "approval_yes", "approval_record"),
        ]
        assert checkpoints[-1]["model_call_index"] == 0
        assert checkpoints[-1]["artifact_sha256"] == approval_artifact["sha256"]

        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        assert [(row["stage"], row["model_call_index"]) for row in calls] == [
            ("spec_gate", 1),
            ("planner", 1),
        ]
        assert _rows(conn, "SELECT * FROM tool_calls") == []
    finally:
        conn.close()

    assert not (run_dir / "workspace").exists()
    assert not (run_dir / "artifacts" / "builder").exists()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for row in trace_rows:
        assert tuple(row) == TRACE_FIELDS
    approval_events = [
        row for row in trace_rows if row["stage"] == "human_gate" and row["event"] == "approval"
    ]
    assert len(approval_events) == 1
    assert approval_events[0]["status"] == "yes"
    assert approval_events[0]["payload_digest"] == approval_artifact["sha256"]

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "approved_pending_builder"
    assert metrics_doc["run_id"] == run_id
    assert metrics_doc["gate_results"] == pause_metrics["gate_results"]
    assert metrics_doc["wall_clock_s"] >= 0.0
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="approved_pending_builder",
        )
        == 1.0
    )
    assert any(
        sample["name"] == "factory_harness_run_duration_seconds_count"
        and sample["labels"] == {"mode": "scripted"}
        and float(sample["value"]) == 1.0
        for sample in metrics_doc["harness_metrics"]["factory_harness_run_duration_seconds"][
            "samples"
        ]
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_human_gate_decisions_total",
            decision="yes",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_human_gate_decisions_total",
            decision="no",
        )
        == 0.0
    )
    assert _metric_value(metrics_doc, "factory_harness_human_gate_pause_duration_seconds") >= 0.0
    # Previous stage families are preserved by the cumulative merge.
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_model_calls_total",
            stage="spec_gate",
            adapter="scripted",
            outcome="success",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_model_calls_total",
            stage="planner",
            adapter="scripted",
            outcome="success",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_stage_runs_total",
            stage="human_gate",
            outcome="pass",
        )
        == 1.0
    )
    assert (
        _metric_value(metrics_doc, "factory_harness_checkpoints_total", stage="human_gate") == 2.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_context_tokens",
            stage="planner",
            kind="selected",
        )
        > 0.0
    )
    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert (
        'factory_harness_runs_total{mode="scripted",outcome="approved_pending_builder"}'
        in prom_text
    )
    _assert_bounded_prom_labels(prom_text)
    _assert_no_run_content_in_prom(prom_text, run_id)


def test_cli_repeated_approve_then_reject_then_approve_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)

    assert main(["approve", run_id, "--by", "Alice", "--note", "first"]) == 0
    capsys.readouterr()
    after_first = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        _metric_value(after_first, "factory_harness_checkpoints_total", stage="human_gate") == 2.0
    )
    assert main(["approve", run_id, "--by", "Bob", "--note", "second"]) == 0
    captured = capsys.readouterr()
    assert "status: approved_pending_builder" in captured.out
    assert "decision: yes" in captured.out
    after_second = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        _metric_value(after_second, "factory_harness_checkpoints_total", stage="human_gate") == 3.0
    )

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "approved_pending_builder"
        assert run["next_stage"] == "builder"
        approvals = _rows(conn, "SELECT * FROM approvals ORDER BY id")
        assert [row["decision"] for row in approvals] == ["yes", "yes"]
        assert [row["approver"] for row in approvals] == ["Alice", "Bob"]
        assert len(_rows(conn, "SELECT * FROM model_calls")) == 2
    finally:
        conn.close()

    assert main(["reject", run_id, "--by", "Carol", "--note", "no go"]) == 0
    captured = capsys.readouterr()
    assert "status: rejected_by_human" in captured.out
    assert "decision: no" in captured.out

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "rejected_by_human"
        assert run["next_stage"] is None
        approvals = _rows(conn, "SELECT * FROM approvals ORDER BY id")
        assert [row["decision"] for row in approvals] == ["yes", "yes", "no"]
        assert approvals[-1]["approver"] == "Carol"
        assert approvals[-1]["note"] == "no go"
        payload = json.loads(
            (run_dir / "artifacts" / "human_gate" / "approval_record.json").read_text(
                encoding="utf-8"
            )
        )["payload"]
        assert payload["decision"] == "no"
        assert payload["approver"] == "Carol"
        assert len(_rows(conn, "SELECT * FROM model_calls")) == 2
    finally:
        conn.close()

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "rejected_by_human"
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="rejected_by_human",
        )
        == 1.0
    )
    assert metrics_doc["harness_metrics"]["factory_harness_runs_total"]["samples"] == [
        {
            "name": "factory_harness_runs_total",
            "labels": {"mode": "scripted", "outcome": "rejected_by_human"},
            "value": 1.0,
        }
    ]
    duration_samples = metrics_doc["harness_metrics"]["factory_harness_run_duration_seconds"][
        "samples"
    ]
    duration_counts = [
        sample
        for sample in duration_samples
        if sample["name"] == "factory_harness_run_duration_seconds_count"
    ]
    assert len(duration_counts) == 1
    assert duration_counts[0]["labels"] == {"mode": "scripted"}
    assert float(duration_counts[0]["value"]) == 1.0
    assert (
        _metric_value(metrics_doc, "factory_harness_checkpoints_total", stage="human_gate") == 4.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_human_gate_decisions_total",
            decision="yes",
        )
        == 2.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_human_gate_decisions_total",
            decision="no",
        )
        == 1.0
    )

    before_metrics = (run_dir / "metrics.json").read_bytes()
    before_trace = (run_dir / "trace.jsonl").read_bytes()
    code = main(["approve", run_id, "--by", "Dave", "--note", "too late"])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_state_error" in captured.err
    conn = _connect(run_dir)
    try:
        assert _rows(conn, "SELECT * FROM runs")[0]["status"] == "rejected_by_human"
        assert len(_rows(conn, "SELECT * FROM approvals")) == 3
        assert len(_rows(conn, "SELECT * FROM model_calls")) == 2
    finally:
        conn.close()
    assert (run_dir / "metrics.json").read_bytes() == before_metrics
    assert (run_dir / "trace.jsonl").read_bytes() == before_trace
    assert _artifact_relpaths(run_dir) == sorted(
        [*_PAUSE_ARTIFACTS, "human_gate/approval_record.json"]
    )

    code = main(["reject", run_id, "--by", "Dave", "--note", "still too late"])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_state_error" in captured.err
    assert "Traceback" not in captured.err
    conn = _connect(run_dir)
    try:
        assert _rows(conn, "SELECT * FROM runs")[0]["status"] == "rejected_by_human"
        assert len(_rows(conn, "SELECT * FROM approvals")) == 3
    finally:
        conn.close()
    assert (run_dir / "metrics.json").read_bytes() == before_metrics
    assert (run_dir / "trace.jsonl").read_bytes() == before_trace


def test_cli_reject_from_paused_ends_rejected_by_human(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)

    code = main(["reject", run_id, "--by", "Carol", "--note", "not ready"])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: rejected_by_human" in captured.out
    assert "decision: no" in captured.out

    with RunStore(run_dir / "state.sqlite3") as store:
        digests = compute_run_digests(store, run_dir, run_id)
    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "rejected_by_human"
        assert run["next_stage"] is None
        approvals = _rows(conn, "SELECT * FROM approvals ORDER BY id")
        assert len(approvals) == 1
        approval = approvals[0]
        assert approval["decision"] == "no"
        assert approval["run_id"] == run_id
        assert approval["spec_digest"] == digests.spec_digest
        assert approval["plan_digest"] == digests.plan_digest
        assert approval["dod_digest"] == digests.dod_digest
        assert approval["template_manifest_digest"] == digests.template_manifest_digest
        assert approval["factory_version"] == FACTORY_VERSION
        assert approval["approver"] == "Carol"
        assert approval["note"] == "not ready"
        assert approval["source_artifact_digest"] is None

        checkpoints = _rows(conn, "SELECT * FROM checkpoints ORDER BY id")
        assert [(row["stage"], row["step"]) for row in checkpoints] == [
            ("spec_gate", "stage_result"),
            ("planner", "stage_result"),
            ("human_gate", "paused_for_approval"),
            ("human_gate", "rejection"),
        ]
        assert len(_rows(conn, "SELECT * FROM model_calls")) == 2
        assert _rows(conn, "SELECT * FROM tool_calls") == []
    finally:
        conn.close()

    assert _artifact_relpaths(run_dir) == sorted(
        [*_PAUSE_ARTIFACTS, "human_gate/approval_record.json"]
    )
    assert not (run_dir / "workspace").exists()
    assert not (run_dir / "artifacts" / "builder").exists()

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "rejected_by_human"
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="rejected_by_human",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_human_gate_decisions_total",
            decision="yes",
        )
        == 0.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_human_gate_decisions_total",
            decision="no",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_stage_runs_total",
            stage="spec_gate",
            outcome="pass",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_stage_runs_total",
            stage="planner",
            outcome="pass",
        )
        == 1.0
    )
    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["stage"] == "human_gate" and row["event"] == "approval" and row["status"] == "no"
        for row in trace_rows
    )


def test_cli_verify_approval_success_tamper_and_no_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)

    before = _state_snapshot(run_dir)
    code = main(["verify-approval", run_id])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_digest_mismatch" in captured.err
    assert _state_snapshot(run_dir) == before

    assert main(["approve", run_id, "--by", "Alice", "--note", "ok"]) == 0
    capsys.readouterr()

    before = _state_snapshot(run_dir)
    code = main(["verify-approval", run_id])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "verified" in captured.out
    assert _state_snapshot(run_dir) == before

    conn = _connect(run_dir)
    try:
        plan_row = _rows(
            conn,
            "SELECT * FROM artifacts WHERE artifact_type = 'plan' AND run_id = ?",
            (run_id,),
        )[0]
    finally:
        conn.close()
    plan_path = run_dir / plan_row["path"]
    original_plan = plan_path.read_bytes()
    document = json.loads(original_plan.decode("utf-8"))
    document["payload"]["service_name"] = "tampered"
    tampered_plan = json.dumps(document).encode("utf-8")
    plan_path.write_bytes(tampered_plan)
    conn = _connect(run_dir)
    try:
        conn.execute(
            "UPDATE artifacts SET sha256 = ? WHERE id = ?",
            (sha256_bytes(tampered_plan), plan_row["id"]),
        )
        conn.commit()
    finally:
        conn.close()

    before = _state_snapshot(run_dir)
    code = main(["verify-approval", run_id])
    captured = capsys.readouterr()
    assert code != 0
    assert "approval_digest_mismatch" in captured.err
    assert _state_snapshot(run_dir) == before

    plan_path.write_bytes(original_plan)
    conn = _connect(run_dir)
    try:
        conn.execute(
            "UPDATE artifacts SET sha256 = ? WHERE id = ?",
            (sha256_bytes(original_plan), plan_row["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    assert main(["verify-approval", run_id]) == 0
    capsys.readouterr()

    conn = _connect(run_dir)
    try:
        conn.execute(
            "UPDATE approvals SET factory_version = ? WHERE run_id = ?",
            ("0.0.0-incompatible", run_id),
        )
        conn.commit()
    finally:
        conn.close()
    code = main(["verify-approval", run_id])
    captured = capsys.readouterr()
    assert code != 0
    assert "approval_digest_mismatch" in captured.err

    conn = _connect(run_dir)
    try:
        conn.execute(
            "UPDATE approvals SET factory_version = ?, plan_digest = ? WHERE run_id = ?",
            (FACTORY_VERSION, "sha256:" + "0" * 64, run_id),
        )
        conn.commit()
    finally:
        conn.close()
    code = main(["verify-approval", run_id])
    captured = capsys.readouterr()
    assert code != 0
    assert "approval_digest_mismatch" in captured.err

    conn = _connect(run_dir)
    try:
        approval = _rows(conn, "SELECT * FROM approvals WHERE run_id = ?", (run_id,))[0]
        assert approval["decision"] == "yes"
    finally:
        conn.close()


def test_cli_replay_import_accepts_rebinds_and_rejects_mismatch_and_live(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)

    # Accepted replay: matching digests/version, run_id rebound, source digest recorded.
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    replay_artifact = tmp_path / "replay-approval.json"
    raw_digest = _write_replay_artifact(replay_artifact, run_dir, run_id)
    code = main(["approve", run_id, "--from-artifact", str(replay_artifact)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: approved_pending_builder" in captured.out
    assert "decision: yes" in captured.out

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "approved_pending_builder"
        assert run["next_stage"] == "builder"
        approvals = _rows(conn, "SELECT * FROM approvals ORDER BY id")
        assert len(approvals) == 1
        approval = approvals[0]
        assert approval["run_id"] == run_id
        assert approval["decision"] == "yes"
        assert approval["approver"] == "replay-bot"
        assert approval["note"] == "pre-recorded approval"
        assert approval["decided_at"] == "2026-12-26T12:00:00Z"
        assert approval["source_artifact_digest"] == raw_digest
        checkpoints = _rows(conn, "SELECT * FROM checkpoints ORDER BY id")
        assert checkpoints[-1]["stage"] == "human_gate"
        assert checkpoints[-1]["step"] == "approval_replay"
        assert checkpoints[-1]["artifact_type"] == "approval_record"
        assert len(_rows(conn, "SELECT * FROM model_calls")) == 2
    finally:
        conn.close()
    payload = json.loads(
        (run_dir / "artifacts" / "human_gate" / "approval_record.json").read_text(encoding="utf-8")
    )["payload"]
    assert payload["run_id"] == run_id
    assert payload["source_artifact_digest"] == raw_digest

    # Mismatched digest replay is rejected without mutating the paused run.
    mismatch_dir, mismatch_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    mismatch_artifact = tmp_path / "replay-mismatch.json"
    _write_replay_artifact(
        mismatch_artifact,
        mismatch_dir,
        mismatch_id,
        plan_digest="sha256:" + "0" * 64,
    )
    before = _state_snapshot(mismatch_dir)
    code = main(["approve", mismatch_id, "--from-artifact", str(mismatch_artifact)])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_digest_mismatch" in captured.err
    assert _state_snapshot(mismatch_dir) == before
    with RunStore(mismatch_dir / "state.sqlite3") as store:
        assert store.get_run(mismatch_id)["status"] == "paused_for_approval"
        assert store.list_approvals(mismatch_id) == []

    # Incompatible factory_version replay is rejected.
    version_artifact = tmp_path / "replay-version.json"
    _write_replay_artifact(
        version_artifact,
        mismatch_dir,
        mismatch_id,
        factory_version="0.0.0-incompatible",
    )
    code = main(["approve", mismatch_id, "--from-artifact", str(version_artifact)])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_digest_mismatch" in captured.err
    with RunStore(mismatch_dir / "state.sqlite3") as store:
        assert store.get_run(mismatch_id)["status"] == "paused_for_approval"
        assert store.list_approvals(mismatch_id) == []

    # Live run rejects replay artifacts but accepts fresh recorded human approval.
    live_dir, live_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    conn = _connect(live_dir)
    try:
        conn.execute("UPDATE runs SET mode = 'live' WHERE run_id = ?", (live_id,))
        conn.commit()
    finally:
        conn.close()
    live_replay = tmp_path / "replay-live.json"
    _write_replay_artifact(live_replay, live_dir, live_id)
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "test-model-alias")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://127.0.0.1:8080/v1")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "live-api-key-value")
    monkeypatch.setattr(
        config_module,
        "make_model_adapter",
        lambda _config: (_ for _ in ()).throw(AssertionError("adapter must not be built")),
    )
    before = _state_snapshot(live_dir)
    code = main(["approve", live_id, "--from-artifact", str(live_replay)])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_replay_rejected" in captured.err
    assert _state_snapshot(live_dir) == before
    with RunStore(live_dir / "state.sqlite3") as store:
        assert store.get_run(live_id)["status"] == "paused_for_approval"
        assert store.list_approvals(live_id) == []

    code = main(["approve", live_id, "--by", "LiveHuman", "--note", "fresh"])
    captured = capsys.readouterr()
    assert code == 0, captured
    with RunStore(live_dir / "state.sqlite3") as store:
        assert store.get_run(live_id)["status"] == "approved_pending_builder"
        approval = store.latest_approval(live_id)
        assert approval is not None
        assert approval["approver"] == "LiveHuman"
        assert approval["source_artifact_digest"] is None
    live_metrics = json.loads((live_dir / "metrics.json").read_text(encoding="utf-8"))
    assert live_metrics["status"] == "approved_pending_builder"
    assert (
        _metric_value(
            live_metrics,
            "factory_harness_runs_total",
            mode="live",
            outcome="approved_pending_builder",
        )
        == 1.0
    )


def test_cli_approval_redaction_scan_approve_reject_and_replay_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    secret = "supersecretTOKENvalue123"
    private_ip = "10.20.30.40"
    sensitive_note = f"Authorization: Bearer {secret} from {private_ip}"
    sensitive_note_replay = f"Authorization: Bearer replaysecretTOKEN987 from {private_ip}"

    def _assert_clean(run_dir: Path, outputs: str) -> None:
        assert secret not in outputs
        assert private_ip not in outputs
        for path in sorted(run_dir.rglob("*")):
            if not path.is_file():
                continue
            data = path.read_bytes()
            assert secret.encode("utf-8") not in data, path
            assert private_ip.encode("utf-8") not in data, path

    # Approve with sensitive note.
    approve_dir, approve_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    code = main(["approve", approve_id, "--by", "Alice", "--note", sensitive_note])
    captured = capsys.readouterr()
    assert code == 0, captured
    _assert_clean(approve_dir, captured.out + captured.err)
    approval = _approval_rows(approve_dir, approve_id)[-1]
    assert secret not in approval["note"]
    assert private_ip not in approval["note"]
    assert "[REDACTED]" in approval["note"]
    payload = json.loads(
        (approve_dir / "artifacts" / "human_gate" / "approval_record.json").read_text(
            encoding="utf-8"
        )
    )["payload"]
    assert secret not in payload["note"]
    assert private_ip not in payload["note"]

    # Reject with sensitive note.
    reject_dir, reject_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    code = main(["reject", reject_id, "--by", "Carol", "--note", sensitive_note])
    captured = capsys.readouterr()
    assert code == 0, captured
    _assert_clean(reject_dir, captured.out + captured.err)
    rejection = _approval_rows(reject_dir, reject_id)[-1]
    assert secret not in rejection["note"]
    assert private_ip not in rejection["note"]
    assert "[REDACTED]" in rejection["note"]

    # Replay import with sensitive note in the pre-recorded artifact.
    replay_dir, replay_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    artifact_path = tmp_path / "sensitive-replay.json"
    _write_replay_artifact(
        artifact_path,
        replay_dir,
        replay_id,
        note=sensitive_note_replay,
    )
    code = main(["approve", replay_id, "--from-artifact", str(artifact_path)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "replaysecretTOKEN987" not in captured.out + captured.err
    assert private_ip not in captured.out + captured.err
    for path in sorted(replay_dir.rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        assert b"replaysecretTOKEN987" not in data, path
        assert private_ip.encode("utf-8") not in data, path
    replay_row = _approval_rows(replay_dir, replay_id)[-1]
    assert "[REDACTED]" in replay_row["note"]


def test_cli_pause_wait_is_excluded_from_active_wall_clock_and_limits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        config_json = json.loads(run["config_json"])
        config_json["paused_at"] = "2026-01-01T00:10:00Z"
        conn.execute(
            "UPDATE runs SET created_at = ?, config_json = ? WHERE run_id = ?",
            (
                "2026-01-01T00:00:00Z",
                json.dumps(config_json, sort_keys=True, separators=(",", ":")),
                run_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    code = main(["approve", run_id, "--by", "Alice", "--note", "waited long"])
    captured = capsys.readouterr()
    assert code == 0, captured

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "approved_pending_builder"
        assert run["error_code"] is None
        assert len(_rows(conn, "SELECT * FROM model_calls")) == 2
    finally:
        conn.close()

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "approved_pending_builder"
    # Pre-pause active work was exactly 10 minutes; the multi-day wait is excluded.
    assert metrics_doc["wall_clock_s"] == pytest.approx(600.0, abs=0.1)
    pause_s = _metric_value(metrics_doc, "factory_harness_human_gate_pause_duration_seconds")
    assert pause_s > 2400.0
    limit_samples = metrics_doc["harness_metrics"]["factory_harness_limit_hits_total"]["samples"]
    assert limit_samples
    assert all(float(sample["value"]) == 0.0 for sample in limit_samples)
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="approved_pending_builder",
        )
        == 1.0
    )


def test_cli_approval_commands_never_construct_model_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    approve_dir, approve_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    reject_dir, reject_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    replay_dir, replay_id = _pause_new_run(runs_dir, capsys, monkeypatch)

    def _forbidden(_config: object) -> object:
        raise AssertionError("approval commands must never build a model adapter")

    monkeypatch.setattr(config_module, "make_model_adapter", _forbidden)
    monkeypatch.setattr(stages, "make_model_adapter", _forbidden)

    code = main(["verify-approval", approve_id])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_digest_mismatch" in captured.err
    assert "AssertionError" not in captured.err

    assert main(["approve", approve_id, "--by", "Alice"]) == 0
    captured = capsys.readouterr()
    assert "AssertionError" not in captured.out + captured.err

    assert main(["verify-approval", approve_id]) == 0
    captured = capsys.readouterr()
    assert "AssertionError" not in captured.out + captured.err

    assert main(["reject", reject_id, "--by", "Carol"]) == 0
    captured = capsys.readouterr()
    assert "AssertionError" not in captured.out + captured.err

    artifact_path = tmp_path / "replay.json"
    _write_replay_artifact(artifact_path, replay_dir, replay_id)
    assert main(["approve", replay_id, "--from-artifact", str(artifact_path)]) == 0
    captured = capsys.readouterr()
    assert "AssertionError" not in captured.out + captured.err

    for run_dir in (approve_dir, reject_dir, replay_dir):
        conn = _connect(run_dir)
        try:
            assert len(_rows(conn, "SELECT * FROM model_calls")) == 2
        finally:
            conn.close()


def test_cli_approve_rejects_blank_approver_without_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    before = _state_snapshot(run_dir)

    code = main(["approve", run_id, "--by", "   "])
    captured = capsys.readouterr()
    assert code != 0
    assert "error:" in captured.err
    assert "approver" in captured.err
    assert "Traceback" not in captured.err
    assert _state_snapshot(run_dir) == before

    code = main(["reject", run_id, "--by", "   "])
    captured = capsys.readouterr()
    assert code != 0
    assert "error:" in captured.err
    assert "approver" in captured.err
    assert "Traceback" not in captured.err
    assert _state_snapshot(run_dir) == before


def test_cli_approve_rejects_note_with_from_artifact_without_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    artifact_path = tmp_path / "replay.json"
    _write_replay_artifact(artifact_path, run_dir, run_id)
    before = _state_snapshot(run_dir)
    secret = "supersecretTOKENvalue123"

    code = main(
        [
            "approve",
            run_id,
            "--from-artifact",
            str(artifact_path),
            "--note",
            f"Authorization: Bearer {secret}",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "error:" in captured.err
    assert "--note" in captured.err
    assert "--from-artifact" in captured.err
    assert secret not in captured.err
    assert "Traceback" not in captured.err
    assert _state_snapshot(run_dir) == before


def test_cli_approval_unknown_run_and_store_open_failure_are_redacted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)

    code = main(["approve", "unknown-10.20.30.40", "--by", "Alice"])
    captured = capsys.readouterr()
    assert code == 2
    assert "error:" in captured.err
    assert "10.20.30.40" not in captured.err
    assert "[REDACTED]" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""

    bad_id = "bad-schema-run"
    bad_dir = runs_dir / bad_id
    bad_dir.mkdir(parents=True)
    conn = sqlite3.connect(bad_dir / "state.sqlite3")
    try:
        conn.execute("PRAGMA user_version = 999")
        conn.commit()
    finally:
        conn.close()
    code = main(["approve", bad_id, "--by", "Alice"])
    captured = capsys.readouterr()
    assert code == 1
    assert "error:" in captured.err
    assert "unsupported RunStore schema version" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""


def test_cli_approval_from_artifact_missing_or_malformed_does_not_mutate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _configure_scripted(monkeypatch, tmp_path)
    run_dir, run_id = _pause_new_run(runs_dir, capsys, monkeypatch)
    before = _state_snapshot(run_dir)

    missing_path = tmp_path / "missing-approval.json"
    code = main(["approve", run_id, "--from-artifact", str(missing_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert "error:" in captured.err
    assert "Traceback" not in captured.err
    assert _state_snapshot(run_dir) == before

    malformed_path = tmp_path / "malformed-approval.json"
    malformed_path.write_text("{not-json", encoding="utf-8")
    code = main(["approve", run_id, "--from-artifact", str(malformed_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert "error:" in captured.err
    assert "Traceback" not in captured.err
    assert _state_snapshot(run_dir) == before

    valid_path = tmp_path / "valid-approval.json"
    _write_replay_artifact(valid_path, run_dir, run_id)
    data = json.loads(valid_path.read_text(encoding="utf-8"))
    data["approver"] = "   "
    blank_path = tmp_path / "blank-approver.json"
    blank_path.write_text(json.dumps(data), encoding="utf-8")
    code = main(["approve", run_id, "--from-artifact", str(blank_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_replay_rejected" in captured.err
    assert "Traceback" not in captured.err
    assert _state_snapshot(run_dir) == before

    with RunStore(run_dir / "state.sqlite3") as store:
        assert store.get_run(run_id)["status"] == "paused_for_approval"
        assert store.list_approvals(run_id) == []
