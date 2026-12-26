from __future__ import annotations

import copy
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from factory_harness.digests import sha256_bytes
from factory_harness.model import ModelRequest, ModelResponse, ModelUnavailableError
from factory_harness.trace import TRACE_FIELDS
from prometheus_client.parser import text_string_to_metric_families
from service_factory.cli import main
from service_factory.pipeline import stages
from service_factory.planner.coverage import validate_plan_coverage
from service_factory.planner.models import DoDPreview, Plan, PlannerOutput
from service_factory.spec.deterministic import run_deterministic_validation

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
PINGPONG_SPEC_DIGEST = "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8"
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


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def _scripted_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fixtures: Path) -> Path:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(fixtures))
    return runs_dir


def _only_run_dir(runs_dir: Path) -> Path:
    entries = sorted(path for path in runs_dir.iterdir() if path.is_dir())
    assert len(entries) == 1, entries
    return entries[0]


def _connect(run_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(run_dir / "state.sqlite3")
    conn.row_factory = sqlite3.Row
    return conn


def _rows(conn: sqlite3.Connection, query: str, params: tuple[Any, ...] = ()) -> list[dict]:
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def _valid_planner_output() -> dict[str, Any]:
    return {
        "plan": {
            "schema_version": "1",
            "service_name": "pingpong",
            "spec_digest": PINGPONG_SPEC_DIGEST,
            "operations": [
                {
                    "method": "POST",
                    "path": "/ping",
                    "operation_id": "ping",
                    "use_case": "publish_pong",
                }
            ],
            "events": [
                {
                    "name": "pong",
                    "role": "produced",
                    "topic": "pingpong.pongs.v1",
                    "handler": "publish_pong",
                }
            ],
        },
        "dod_preview": {
            "schema_version": "1",
            "spec_digest": PINGPONG_SPEC_DIGEST,
            "checks": [
                {
                    "id": "ping-accepted",
                    "type": "http_smoke",
                    "description": "POST /ping accepts a ping",
                },
                {
                    "id": "pong-emitted",
                    "type": "kafka_event",
                    "description": "A pong event is observed after ping-accepted",
                },
            ],
        },
    }


def _write_fixture(
    fixtures_dir: Path,
    scenario: str,
    stage: str,
    index: int,
    structured: Any,
) -> None:
    path = fixtures_dir / scenario / stage / f"{index}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "structured": structured,
        "tokens_in": 10,
        "tokens_out": 2,
        "finish_reason": "stop",
        "tool_calls": [],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_passing_gate(fixtures_dir: Path, scenario: str) -> None:
    _write_fixture(fixtures_dir, scenario, "spec_gate", 1, {"findings": []})


def _metric_value(metrics_doc: dict[str, Any], family: str, **labels: str) -> float:
    for sample in metrics_doc["harness_metrics"][family]["samples"]:
        if sample["labels"] == labels:
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family} {labels}")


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
    for forbidden in (
        run_id,
        "pingpong",
        "specs/pingpong",
        "spec.yaml",
        "pingpong.pongs.v1",
        "publish_pong",
    ):
        assert forbidden not in prom_text


def test_cli_run_scripted_boundary_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _scripted_env(monkeypatch, tmp_path, REPO_ROOT / "fixtures" / "scripted")

    exit_code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 0
    run_dir = _only_run_dir(runs_dir)
    run_id = run_dir.name

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "paused_for_approval"
        assert run["next_stage"] == "human_gate"
        assert run["spec_digest"] == PINGPONG_SPEC_DIGEST
        assert run["error_code"] is None
        config_json = json.loads(run["config_json"])
        assert "api_key" not in config_json
        assert "base_url" not in config_json
        assert isinstance(config_json.get("paused_at"), str)
        assert config_json["paused_at"].endswith("Z")

        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        assert [(row["stage"], row["artifact_type"]) for row in artifacts] == [
            ("spec_gate", "validation_verdict"),
            ("spec_gate", "normalized_spec"),
            ("planner", "plan"),
            ("planner", "dod_preview"),
        ]
        envelopes: dict[str, dict[str, Any]] = {}
        for row in artifacts:
            path = run_dir / row["path"]
            assert path.is_file()
            data = path.read_bytes()
            assert row["sha256"] == sha256_bytes(data)
            envelope = json.loads(data)
            assert set(envelope) == {
                "schema_version",
                "run_id",
                "stage",
                "artifact_type",
                "created_at",
                "payload",
            }
            assert envelope["run_id"] == run_id
            assert envelope["stage"] == row["stage"]
            assert envelope["artifact_type"] == row["artifact_type"]
            envelopes[row["artifact_type"]] = envelope

        plan = Plan.model_validate(envelopes["plan"]["payload"])
        dod_preview = DoDPreview.model_validate(envelopes["dod_preview"]["payload"])
        spec_result = run_deterministic_validation(PINGPONG_DIR)
        assert spec_result.spec is not None
        validate_plan_coverage(
            spec_result.spec,
            PlannerOutput(plan=plan, dod_preview=dod_preview),
        )
        assert plan.spec_digest == PINGPONG_SPEC_DIGEST
        assert dod_preview.spec_digest == PINGPONG_SPEC_DIGEST

        checkpoints = _rows(conn, "SELECT * FROM checkpoints ORDER BY id")
        assert [(row["stage"], row["model_call_index"]) for row in checkpoints] == [
            ("spec_gate", 1),
            ("planner", 1),
            ("human_gate", 0),
        ]
        assert checkpoints[0]["artifact_type"] == "validation_verdict"
        assert checkpoints[1]["artifact_type"] == "plan"
        assert checkpoints[2]["step"] == "paused_for_approval"
        assert checkpoints[2]["artifact_type"] is None
        assert checkpoints[2]["artifact_path"] is None
        assert checkpoints[2]["artifact_sha256"] is None

        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        assert [(row["stage"], row["model_call_index"]) for row in calls] == [
            ("spec_gate", 1),
            ("planner", 1),
        ]
        assert all(row["status"] == "committed" for row in calls)
        assert (calls[0]["tokens_in"], calls[0]["tokens_out"]) == (10, 2)
        assert (calls[1]["tokens_in"], calls[1]["tokens_out"]) == (120, 80)

        assert _rows(conn, "SELECT * FROM approvals") == []
    finally:
        conn.close()

    assert not (run_dir / "workspace").exists()
    assert not (run_dir / "artifacts" / "spec_gate" / "paused_for_approval.json").exists()
    assert not (run_dir / "artifacts" / "human_gate" / "approval_record.json").exists()

    trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    assert "paused_for_approval" in trace_text
    trace_rows = [json.loads(line) for line in trace_text.splitlines() if line.strip()]
    for row in trace_rows:
        assert tuple(row) == TRACE_FIELDS
    for stage in ("spec_gate", "planner"):
        events = {row["event"] for row in trace_rows if row["stage"] == stage}
        assert {"stage_started", "model_request", "model_response", "gate_result"} <= events
    human_events = [row for row in trace_rows if row["stage"] == "human_gate"]
    assert {row["event"] for row in human_events} == {
        "stage_started",
        "transition",
        "gate_result",
    }
    transition_event = next(row for row in human_events if row["event"] == "transition")
    assert transition_event["status"] == "paused_for_approval"
    assert all(row["event"] not in {"model_request", "model_response"} for row in human_events)
    assert "untrusted data" not in trace_text
    assert '"messages"' not in trace_text
    assert "publish_pong" not in trace_text
    assert "pingpong.pongs.v1" not in trace_text

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "paused_for_approval"
    assert metrics_doc["run_id"] == run_id
    assert metrics_doc["mode"] == "scripted"
    assert metrics_doc["gate_results"] == [
        {"stage": "spec_gate", "status": "pass"},
        {"stage": "planner", "status": "pass"},
        {"stage": "human_gate", "status": "paused_for_approval"},
    ]
    # Pause is intentionally non-terminal: no run-level outcome yet.
    assert (
        metrics_doc["harness_metrics"].get("factory_harness_runs_total", {"samples": []})["samples"]
        == []
    )
    assert (
        metrics_doc["harness_metrics"].get("factory_harness_run_duration_seconds", {"samples": []})[
            "samples"
        ]
        == []
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_human_gate_pause_duration_seconds",
        )
        == 0.0
    )
    for decision in ("yes", "no"):
        assert (
            _metric_value(
                metrics_doc,
                "factory_harness_human_gate_decisions_total",
                decision=decision,
            )
            == 0.0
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
        _metric_value(
            metrics_doc,
            "factory_harness_checkpoints_total",
            stage="human_gate",
        )
        == 1.0
    )

    metrics_prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    for family_name in (
        "factory_harness_stage_runs_total",
        "factory_harness_stage_duration_seconds",
        "factory_harness_model_calls_total",
        "factory_harness_model_call_duration_seconds",
        "factory_harness_model_tokens_total",
        "factory_harness_model_schema_retries_total",
        "factory_harness_model_errors_total",
        "factory_harness_context_tokens",
        "factory_harness_checkpoints_total",
        "factory_harness_context_compactions_total",
        "factory_harness_limit_hits_total",
        "factory_harness_human_gate_pause_duration_seconds",
        "factory_harness_human_gate_decisions_total",
    ):
        assert family_name in metrics_prom, family_name
    assert 'stage="planner"' in metrics_prom
    assert 'stage="human_gate"' in metrics_prom
    assert 'decision="yes"' in metrics_prom
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_context_tokens",
            stage="planner",
            kind="selected",
        )
        > 0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_context_tokens",
            stage="planner",
            kind="available",
        )
        == 30000.0
    )
    _assert_bounded_prom_labels(metrics_prom)
    _assert_no_run_content_in_prom(metrics_prom, run_id)

    assert run_id in captured.out
    assert "status: paused_for_approval" in captured.out
    assert "next_stage: human_gate" in captured.out


def test_cli_run_coverage_invalid_retry_then_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "fixtures"
    scenario = "retry"
    _write_passing_gate(fixtures, scenario)
    invalid = copy.deepcopy(_valid_planner_output())
    invalid["dod_preview"]["checks"] = invalid["dod_preview"]["checks"][:1]
    _write_fixture(fixtures, scenario, "planner", 1, invalid)
    _write_fixture(fixtures, scenario, "planner", 2, _valid_planner_output())
    runs_dir = _scripted_env(monkeypatch, tmp_path, fixtures)
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)

    exit_code = main(["run", str(PINGPONG_DIR)])
    capsys.readouterr()

    assert exit_code == 0
    run_dir = _only_run_dir(runs_dir)

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "paused_for_approval"
        assert run["next_stage"] == "human_gate"
        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        planner_calls = [row for row in calls if row["stage"] == "planner"]
        assert [row["model_call_index"] for row in planner_calls] == [1, 2]
        assert all(row["status"] == "committed" for row in planner_calls)
        checkpoints = _rows(conn, "SELECT * FROM checkpoints ORDER BY id")
        assert [(row["stage"], row["model_call_index"]) for row in checkpoints] == [
            ("spec_gate", 1),
            ("planner", 2),
            ("human_gate", 0),
        ]
        artifacts = {
            row["artifact_type"]: row for row in _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        }
        assert {"plan", "dod_preview"} <= set(artifacts)
        plan_payload = json.loads(
            (run_dir / artifacts["plan"]["path"]).read_text(encoding="utf-8")
        )["payload"]
        dod_payload = json.loads(
            (run_dir / artifacts["dod_preview"]["path"]).read_text(encoding="utf-8")
        )["payload"]
        spec_result = run_deterministic_validation(PINGPONG_DIR)
        assert spec_result.spec is not None
        output = PlannerOutput(
            plan=Plan.model_validate(plan_payload),
            dod_preview=DoDPreview.model_validate(dod_payload),
        )
        validate_plan_coverage(spec_result.spec, output)
    finally:
        conn.close()

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_model_schema_retries_total",
            stage="planner",
        )
        >= 1.0
    )


def test_cli_run_coverage_exhaustion_plan_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "fixtures"
    scenario = "bad"
    _write_passing_gate(fixtures, scenario)
    invalid = copy.deepcopy(_valid_planner_output())
    invalid["plan"]["events"] = []
    for index in (1, 2, 3):
        _write_fixture(fixtures, scenario, "planner", index, invalid)
    runs_dir = _scripted_env(monkeypatch, tmp_path, fixtures)
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)

    exit_code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)
    run_id = run_dir.name

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "plan_failed"
        assert run["error_code"] == "plan_coverage_invalid"
        assert run["next_stage"] is None
        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        assert [row["artifact_type"] for row in artifacts] == [
            "validation_verdict",
            "normalized_spec",
        ]
        assert all(row["stage"] == "spec_gate" for row in artifacts)
        assert not (run_dir / "artifacts" / "planner" / "plan.json").exists()
        assert not (run_dir / "artifacts" / "planner" / "dod_preview.json").exists()
        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        planner_calls = [row for row in calls if row["stage"] == "planner"]
        assert [row["model_call_index"] for row in planner_calls] == [1, 2, 3]
        assert all(row["status"] == "committed" for row in planner_calls)
        checkpoints = _rows(conn, "SELECT * FROM checkpoints ORDER BY id")
        assert [(row["stage"], row["model_call_index"]) for row in checkpoints] == [
            ("spec_gate", 1),
        ]
    finally:
        conn.close()

    trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    trace_rows = [json.loads(line) for line in trace_text.splitlines() if line.strip()]
    assert any(
        row["stage"] == "planner"
        and row["event"] == "gate_result"
        and row["status"] == "plan_failed"
        and row["error_code"] == "plan_coverage_invalid"
        for row in trace_rows
    )
    assert any(
        row["stage"] == "planner" and row["event"] == "gate_result" and row["status"] == "fail"
        for row in trace_rows
    )

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "plan_failed"
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="plan_failed",
        )
        == 1.0
    )
    metrics_prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert 'factory_harness_runs_total{mode="scripted",outcome="plan_failed"}' in metrics_prom
    assert "factory_harness_run_duration_seconds" in metrics_prom
    _assert_bounded_prom_labels(metrics_prom)
    _assert_no_run_content_in_prom(metrics_prom, run_id)

    assert "error:" in captured.err
    assert "missing event pong" in captured.err
    assert run_id in captured.out
    assert "status: plan_failed" in captured.out


def test_cli_run_schema_invalid_exhaustion_plan_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "fixtures"
    scenario = "schema-bad"
    _write_passing_gate(fixtures, scenario)
    for index in (1, 2, 3):
        _write_fixture(
            fixtures,
            scenario,
            "planner",
            index,
            {"plan": "not-an-object", "dod_preview": {}},
        )
    runs_dir = _scripted_env(monkeypatch, tmp_path, fixtures)
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)

    exit_code = main(["run", str(PINGPONG_DIR)])
    capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)
    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "plan_failed"
        assert run["error_code"] == "model_output_invalid"
        assert run["next_stage"] is None
        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        planner_calls = [row for row in calls if row["stage"] == "planner"]
        assert [row["model_call_index"] for row in planner_calls] == [1, 2, 3]
    finally:
        conn.close()
    assert not (run_dir / "artifacts" / "planner" / "plan.json").exists()
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "plan_failed"


def test_cli_run_planner_limit_exceeded_stops_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_text = (REPO_ROOT / "config" / "factory.toml").read_text(encoding="utf-8")
    old_block = "[limits.stages.planner]\nmax_calls = 4"
    assert old_block in config_text
    config_path = tmp_path / "factory.toml"
    config_path.write_text(
        config_text.replace(old_block, "[limits.stages.planner]\nmax_calls = 1", 1),
        encoding="utf-8",
    )

    fixtures = tmp_path / "fixtures"
    scenario = "limit"
    _write_passing_gate(fixtures, scenario)
    invalid = copy.deepcopy(_valid_planner_output())
    invalid["plan"]["events"] = []
    _write_fixture(fixtures, scenario, "planner", 1, invalid)
    _write_fixture(fixtures, scenario, "planner", 2, _valid_planner_output())
    runs_dir = _scripted_env(monkeypatch, tmp_path, fixtures)
    monkeypatch.setenv("FACTORY_CONFIG", str(config_path))
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)

    exit_code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)
    run_id = run_dir.name

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "limit_exceeded"
        assert run["error_code"] == "limit_exceeded"
        assert run["next_stage"] is None
        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        assert [row["artifact_type"] for row in artifacts] == [
            "validation_verdict",
            "normalized_spec",
        ]
        assert all(row["stage"] == "spec_gate" for row in artifacts)
        assert not (run_dir / "artifacts" / "planner" / "plan.json").exists()
        assert not (run_dir / "artifacts" / "planner" / "dod_preview.json").exists()
        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        planner_calls = [row for row in calls if row["stage"] == "planner"]
        assert len(planner_calls) == 1
        assert planner_calls[0]["status"] == "committed"
    finally:
        conn.close()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["stage"] == "planner"
        and row["event"] == "limit"
        and row["status"] == "limit_exceeded"
        and row["error_code"] == "limit_exceeded"
        for row in trace_rows
    )

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "limit_exceeded"
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="limit_exceeded",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_limit_hits_total",
            limit="iterations",
        )
        >= 1.0
    )
    metrics_prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert 'outcome="limit_exceeded"' in metrics_prom
    assert "factory_harness_run_duration_seconds" in metrics_prom
    _assert_bounded_prom_labels(metrics_prom)
    _assert_no_run_content_in_prom(metrics_prom, run_id)
    assert "limit exceeded" in captured.err


def test_cli_run_spec_gate_rejection_stops_before_planner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _scripted_env(monkeypatch, tmp_path, REPO_ROOT / "fixtures" / "scripted")
    rejection_case = REPO_ROOT / "specs" / "corpus" / "rejections" / "unsupported-capability"

    exit_code = main(["run", str(rejection_case)])
    captured = capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)
    run_id = run_dir.name
    assert (run_dir / "state.sqlite3").is_file()
    assert (run_dir / "trace.jsonl").is_file()
    assert (run_dir / "metrics.json").is_file()
    assert (run_dir / "metrics.prom").is_file()

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "rejected_spec"
        assert run["next_stage"] is None
        assert run["error_code"] is None
        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        assert [(row["stage"], row["artifact_type"]) for row in artifacts] == [
            ("spec_gate", "validation_verdict")
        ]
        assert not (run_dir / "artifacts" / "spec_gate" / "normalized_spec.json").exists()
        assert not (run_dir / "artifacts" / "planner" / "plan.json").exists()
        assert not (run_dir / "artifacts" / "planner" / "dod_preview.json").exists()
        assert _rows(conn, "SELECT * FROM model_calls") == []
    finally:
        conn.close()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["stage"] == "spec_gate" and row["event"] == "gate_result" and row["status"] == "fail"
        for row in trace_rows
    )
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "rejected_spec"
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="rejected_spec",
        )
        == 1.0
    )
    metrics_prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert 'outcome="rejected_spec"' in metrics_prom
    assert "unsupported_feature" in captured.err
    assert run_id in captured.out
    assert "status: rejected_spec" in captured.out


def test_cli_run_planner_model_unavailable_fails_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))

    class _PlannerUnavailableAdapter:
        def __init__(self) -> None:
            self.stages: list[str] = []

        def complete(self, request: ModelRequest) -> ModelResponse:
            stage = str(request.metadata.get("stage"))
            self.stages.append(stage)
            if stage == "spec_gate":
                return ModelResponse(
                    structured={"findings": []},
                    tokens_in=10,
                    tokens_out=2,
                    finish_reason="stop",
                )
            raise ModelUnavailableError("planner endpoint down")

    adapter = _PlannerUnavailableAdapter()

    def _make_adapter(_config: object) -> tuple[object, str]:
        return adapter, "scripted"

    monkeypatch.setattr(stages, "make_model_adapter", _make_adapter)

    exit_code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert adapter.stages == ["spec_gate", "planner", "planner", "planner"]
    run_dir = _only_run_dir(runs_dir)
    assert (run_dir / "trace.jsonl").is_file()
    assert (run_dir / "metrics.json").is_file()
    assert (run_dir / "metrics.prom").is_file()

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "failed"
        assert run["error_code"] == "model_unavailable"
        assert run["next_stage"] is None
        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        assert [(row["stage"], row["status"]) for row in calls] == [
            ("spec_gate", "committed"),
            ("planner", "failed"),
            ("planner", "failed"),
            ("planner", "failed"),
        ]
        planner_calls = [row for row in calls if row["stage"] == "planner"]
        assert all(row["error_code"] == "model_unavailable" for row in planner_calls)
        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        assert [(row["stage"], row["artifact_type"]) for row in artifacts] == [
            ("spec_gate", "validation_verdict"),
            ("spec_gate", "normalized_spec"),
        ]
    finally:
        conn.close()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["stage"] == "planner"
        and row["event"] == "gate_result"
        and row["status"] == "model_unavailable"
        and row["error_code"] == "model_unavailable"
        for row in trace_rows
    )
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "failed"
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="failed",
        )
        == 1.0
    )
    assert "model unavailable" in captured.err
    assert "status: failed" in captured.out


def test_cli_run_planner_adapter_error_fails_without_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "fixtures"
    scenario = "missing-planner"
    _write_passing_gate(fixtures, scenario)
    runs_dir = _scripted_env(monkeypatch, tmp_path, fixtures)
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)

    exit_code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)
    assert (run_dir / "trace.jsonl").is_file()
    assert (run_dir / "metrics.json").is_file()
    assert (run_dir / "metrics.prom").is_file()

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "failed"
        assert run["error_code"] == "adapter_error"
        assert run["next_stage"] is None
        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY id")
        planner_calls = [row for row in calls if row["stage"] == "planner"]
        assert len(planner_calls) == 1
        assert planner_calls[0]["model_call_index"] == 1
        assert planner_calls[0]["status"] == "failed"
        assert planner_calls[0]["error_code"] == "adapter_error"
    finally:
        conn.close()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["stage"] == "planner"
        and row["event"] == "gate_result"
        and row["status"] == "adapter_error"
        and row["error_code"] == "adapter_error"
        for row in trace_rows
    )
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "failed"
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="failed",
        )
        == 1.0
    )
    assert "model adapter error" in captured.err
    assert "status: failed" in captured.out


def test_cli_run_planner_token_limit_exceeded_stops_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_text = (REPO_ROOT / "config" / "factory.toml").read_text(encoding="utf-8")
    old_block = "[limits.stages.planner]\nmax_calls = 4\nmax_tokens = 30000\nmax_wall_clock_s = 180"
    new_block = "[limits.stages.planner]\nmax_calls = 4\nmax_tokens = 1\nmax_wall_clock_s = 180"
    assert old_block in config_text
    config_path = tmp_path / "factory.toml"
    config_path.write_text(config_text.replace(old_block, new_block, 1), encoding="utf-8")
    runs_dir = _scripted_env(monkeypatch, tmp_path, REPO_ROOT / "fixtures" / "scripted")
    monkeypatch.setenv("FACTORY_CONFIG", str(config_path))

    exit_code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)
    run_id = run_dir.name
    assert (run_dir / "trace.jsonl").is_file()
    assert (run_dir / "metrics.json").is_file()
    assert (run_dir / "metrics.prom").is_file()

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "limit_exceeded"
        assert run["error_code"] == "limit_exceeded"
        assert run["next_stage"] is None
        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY id")
        assert [(row["stage"], row["artifact_type"]) for row in artifacts] == [
            ("spec_gate", "validation_verdict"),
            ("spec_gate", "normalized_spec"),
        ]
        assert all(row["stage"] == "spec_gate" for row in artifacts)
        assert not (run_dir / "artifacts" / "planner" / "plan.json").exists()
        assert not (run_dir / "artifacts" / "planner" / "dod_preview.json").exists()
    finally:
        conn.close()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["stage"] == "planner"
        and row["event"] == "limit"
        and row["status"] == "limit_exceeded"
        and row["error_code"] == "limit_exceeded"
        for row in trace_rows
    )
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "limit_exceeded"
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="limit_exceeded",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics_doc,
            "factory_harness_limit_hits_total",
            limit="tokens",
        )
        >= 1.0
    )
    metrics_prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert 'outcome="limit_exceeded"' in metrics_prom
    _assert_bounded_prom_labels(metrics_prom)
    _assert_no_run_content_in_prom(metrics_prom, run_id)
    assert "limit exceeded" in captured.err
    assert "status: limit_exceeded" in captured.out


def test_cli_run_missing_spec_folder_returns_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))

    exit_code = main(["run", str(tmp_path / "does-not-exist")])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert "error:" in captured.err
    assert not runs_dir.exists()


def test_cli_run_stage_config_failure_creates_no_run_dir_and_redacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "configured-secret-value"
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "dummy")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://localhost:8080/v1")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", secret)

    def _fail(_limits: object) -> object:
        raise RuntimeError(f"stage config broken for {secret}")

    monkeypatch.setattr(stages, "load_stage_configs", _fail)
    exit_code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert not runs_dir.exists()
    assert secret not in captured.out + captured.err
    assert "[REDACTED]" in captured.err
