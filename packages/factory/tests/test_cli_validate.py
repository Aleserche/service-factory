from __future__ import annotations

import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from factory_harness.digests import sha256_bytes
from factory_harness.model import ModelRequest, ModelResponse, ScriptedAdapter
from factory_harness.trace import TRACE_FIELDS
from service_factory.cli import main
from service_factory.config import FactoryConfig
from service_factory.pipeline import stages
from service_factory.pipeline.stages import run_validate

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
REJECTION_CASE = REPO_ROOT / "specs" / "corpus" / "rejections" / "unsupported-capability"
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


def _write_fixture(
    fixtures_dir: Path,
    scenario: str,
    index: int,
    structured: Any,
) -> None:
    path = fixtures_dir / scenario / "spec_gate" / f"{index}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "structured": structured,
        "tokens_in": 10,
        "tokens_out": 2,
        "finish_reason": "stop",
        "tool_calls": [],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _copy_pingpong(tmp_path: Path) -> Path:
    destination = tmp_path / "spec"
    shutil.copytree(PINGPONG_DIR, destination)
    return destination


def test_cli_validate_scripted_pass_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _scripted_env(monkeypatch, tmp_path, REPO_ROOT / "fixtures" / "scripted")

    exit_code = main(["validate", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 0
    run_dir = _only_run_dir(runs_dir)
    run_id = run_dir.name
    assert re.fullmatch(r"\d{8}T\d{6}Z-pingpong-[0-9a-f]{6}", run_id)

    assert (run_dir / "state.sqlite3").is_file()
    assert (run_dir / "trace.jsonl").is_file()
    assert (run_dir / "metrics.json").is_file()
    assert (run_dir / "metrics.prom").is_file()
    assert not (run_dir / "workspace").exists()

    conn = _connect(run_dir)
    try:
        runs = _rows(conn, "SELECT * FROM runs")
        assert len(runs) == 1
        run = runs[0]
        assert run["run_id"] == run_id
        assert run["service_name"] == "pingpong"
        assert run["status"] == "completed"
        assert run["next_stage"] == "planner"
        assert run["spec_digest"].startswith("sha256:")
        assert run["error_code"] is None
        config_json = json.loads(run["config_json"])
        assert config_json["model_mode"] == "scripted"
        assert config_json["scenario"] == "default"
        assert "api_key" not in config_json
        assert "base_url" not in config_json

        artifacts = _rows(conn, "SELECT * FROM artifacts ORDER BY artifact_type")
        assert [row["artifact_type"] for row in artifacts] == [
            "normalized_spec",
            "validation_verdict",
        ]
        assert all(row["stage"] == "spec_gate" for row in artifacts)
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
            assert envelope["schema_version"] == "1"
            assert envelope["run_id"] == run_id
            assert envelope["stage"] == "spec_gate"
            assert envelope["artifact_type"] == row["artifact_type"]
            assert envelope["created_at"]
            envelopes[row["artifact_type"]] = envelope
        verdict_payload = envelopes["validation_verdict"]["payload"]
        assert verdict_payload["status"] == "pass"
        assert verdict_payload["errors"] == []
        assert verdict_payload["spec_digest"] == run["spec_digest"]
        normalized_payload = envelopes["normalized_spec"]["payload"]
        assert normalized_payload["schema_version"] == "1"
        assert normalized_payload["spec_digest"] == run["spec_digest"]
        assert normalized_payload["service_name"] == "pingpong"

        checkpoints = _rows(conn, "SELECT * FROM checkpoints")
        assert len(checkpoints) == 1
        checkpoint = checkpoints[0]
        assert checkpoint["stage"] == "spec_gate"
        assert checkpoint["model_call_index"] == 1
        assert checkpoint["artifact_type"] == "validation_verdict"
        counters = json.loads(checkpoint["counters_json"])
        assert counters["iterations"] == 1
        assert counters["stage_calls"] == 1
        assert counters["tokens_in"] == 10
        assert counters["tokens_out"] == 2

        calls = _rows(conn, "SELECT * FROM model_calls")
        assert len(calls) == 1
        call = calls[0]
        assert call["stage"] == "spec_gate"
        assert call["model_call_index"] == 1
        assert call["status"] == "committed"
        assert call["adapter"] == "scripted"
        assert call["scenario"] == "default"
        assert call["request_digest"].startswith("sha256:")
        assert call["response_json"] is not None
        assert call["tokens_in"] == 10
        assert call["tokens_out"] == 2
    finally:
        conn.close()

    trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    trace_rows = [json.loads(line) for line in trace_text.splitlines() if line.strip()]
    assert trace_rows
    for row in trace_rows:
        assert tuple(row) == TRACE_FIELDS
        assert len(row) == 13
        assert row["run_id"] == run_id
    events = {row["event"] for row in trace_rows}
    assert {"stage_started", "model_request", "model_response", "gate_result"} <= events
    assert "spec_data" not in trace_text
    assert "findings" not in trace_text
    assert "untrusted data" not in trace_text
    assert '"messages"' not in trace_text

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["schema_version"] == "1"
    assert metrics_doc["run_id"] == run_id
    assert metrics_doc["mode"] == "scripted"
    assert metrics_doc["factory_version"] == "0.1.0"
    assert metrics_doc["status"] == "completed"
    assert isinstance(metrics_doc["gate_results"], list)
    assert metrics_doc["manual_edits"] == 0
    assert isinstance(metrics_doc["wall_clock_s"], (int, float))
    assert metrics_doc["harness_metrics"]
    metrics_prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert "factory_harness_stage_runs_total" in metrics_prom
    assert "factory_harness_context_tokens" in metrics_prom

    assert run_id in captured.out
    assert "status: pass" in captured.out


def test_cli_validate_missing_spec_folder_returns_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))

    exit_code = main(["validate", str(tmp_path / "does-not-exist")])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert "error:" in captured.err
    assert not runs_dir.exists()


def test_cli_validate_deterministic_rejection_writes_only_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = _scripted_env(monkeypatch, tmp_path, REPO_ROOT / "fixtures" / "scripted")

    exit_code = main(["validate", str(REJECTION_CASE)])
    captured = capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)
    run_id = run_dir.name

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "rejected_spec"
        assert run["next_stage"] is None
        assert run["spec_digest"].startswith("sha256:")
        assert run["error_code"] is None

        artifacts = _rows(conn, "SELECT * FROM artifacts")
        assert len(artifacts) == 1
        assert artifacts[0]["artifact_type"] == "validation_verdict"
        verdict_path = run_dir / artifacts[0]["path"]
        assert verdict_path.is_file()
        verdict = json.loads(verdict_path.read_text(encoding="utf-8"))["payload"]
        assert verdict["status"] == "rejected"
        assert verdict["spec_digest"] == run["spec_digest"]
        assert verdict["errors"]
        for error in verdict["errors"]:
            assert {"code", "rule_id", "location", "message"} <= set(error)
        assert any(
            error["code"] == "unsupported_feature"
            and error["location"].startswith("spec.yaml:requires")
            for error in verdict["errors"]
        )

        assert not (run_dir / "artifacts" / "spec_gate" / "normalized_spec.json").exists()
        assert not (run_dir / "workspace").exists()
        assert (run_dir / "trace.jsonl").is_file()
        assert (run_dir / "metrics.json").is_file()
        assert (run_dir / "metrics.prom").is_file()

        checkpoints = _rows(conn, "SELECT * FROM checkpoints")
        assert len(checkpoints) == 1
        assert checkpoints[0]["model_call_index"] == 0
        assert _rows(conn, "SELECT * FROM model_calls") == []
    finally:
        conn.close()

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "rejected_spec"
    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["event"] == "gate_result" and row["status"] in {"fail", "rejected"}
        for row in trace_rows
    )
    assert "unsupported_feature" in captured.err
    assert run_id in captured.out
    assert "status: rejected" in captured.out


def test_cli_validate_semantic_contradiction_rejects_with_verdict_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "fixtures"
    scenario = "contradiction"
    _write_fixture(
        fixtures,
        scenario,
        1,
        {
            "findings": [
                {
                    "code": "semantic_contradiction",
                    "rule_id": "semantic_review",
                    "location": "spec.yaml:purpose",
                    "message": "purpose contradicts synchronous contract",
                    "severity": "error",
                }
            ]
        },
    )
    runs_dir = _scripted_env(monkeypatch, tmp_path, fixtures)
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)
    spec_dir = _copy_pingpong(tmp_path)

    exit_code = main(["validate", str(spec_dir)])
    capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "rejected_spec"
        assert run["next_stage"] is None
        artifacts = _rows(conn, "SELECT * FROM artifacts")
        assert len(artifacts) == 1
        assert artifacts[0]["artifact_type"] == "validation_verdict"
        verdict = json.loads((run_dir / artifacts[0]["path"]).read_text(encoding="utf-8"))
        payload = verdict["payload"]
        assert payload["status"] == "rejected"
        assert any(error["code"] == "semantic_contradiction" for error in payload["errors"])
        assert not (run_dir / "artifacts" / "spec_gate" / "normalized_spec.json").exists()
        assert not (run_dir / "workspace").exists()
        checkpoints = _rows(conn, "SELECT * FROM checkpoints")
        assert len(checkpoints) == 1
        assert checkpoints[0]["model_call_index"] == 1
        calls = _rows(conn, "SELECT * FROM model_calls")
        assert len(calls) == 1
        assert calls[0]["status"] == "committed"
    finally:
        conn.close()


def test_cli_validate_malformed_semantic_review_retries_then_rejects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "fixtures"
    scenario = "malformed"
    for index in (1, 2, 3):
        _write_fixture(fixtures, scenario, index, {"findings": "not-a-list"})
    runs_dir = _scripted_env(monkeypatch, tmp_path, fixtures)
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)
    spec_dir = _copy_pingpong(tmp_path)

    exit_code = main(["validate", str(spec_dir)])
    capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)

    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "rejected_spec"
        artifacts = _rows(conn, "SELECT * FROM artifacts")
        assert [row["artifact_type"] for row in artifacts] == ["validation_verdict"]
        verdict = json.loads((run_dir / artifacts[0]["path"]).read_text(encoding="utf-8"))
        payload = verdict["payload"]
        assert any(error["code"] == "semantic_review_invalid" for error in payload["errors"])
        calls = _rows(conn, "SELECT * FROM model_calls ORDER BY model_call_index")
        assert [call["model_call_index"] for call in calls] == [1, 2, 3]
        assert all(call["status"] == "committed" for call in calls)
        checkpoints = _rows(conn, "SELECT * FROM checkpoints")
        assert len(checkpoints) == 1
        assert checkpoints[0]["model_call_index"] == 3
    finally:
        conn.close()

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    required_family = metrics_doc["harness_metrics"]["factory_harness_model_schema_retries_total"]
    retry_samples = [
        sample
        for sample in required_family["samples"]
        if sample["labels"] == {"stage": "spec_gate"}
    ]
    assert retry_samples and retry_samples[0]["value"] == 2.0
    metrics_prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert "factory_harness_model_schema_retries_total" in metrics_prom

    trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    trace_rows = [json.loads(line) for line in trace_text.splitlines() if line.strip()]
    assert all(tuple(row) == TRACE_FIELDS for row in trace_rows)
    assert "not-a-list" not in trace_text
    assert "spec_data" not in trace_text
    assert "untrusted data" not in trace_text
    assert '"structured"' not in trace_text


def test_cli_validate_model_unavailable_redacts_live_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "dummy")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "dummy-secret")

    exit_code = main(["validate", str(PINGPONG_DIR)])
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
        assert run["error_code"] == "model_unavailable"
        assert "dummy-secret" not in run["config_json"]
        assert "127.0.0.1" not in run["config_json"]
        calls = _rows(conn, "SELECT * FROM model_calls")
        assert calls
        assert all(call["status"] == "failed" for call in calls)
        assert all(call["error_code"] == "model_unavailable" for call in calls)
    finally:
        conn.close()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(row["error_code"] == "model_unavailable" for row in trace_rows)
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "failed"

    for path in sorted(runs_dir.rglob("*")):
        if path.is_file():
            assert b"dummy-secret" not in path.read_bytes(), f"secret leaked in {path}"
    combined_output = captured.out + captured.err
    assert "dummy-secret" not in combined_output
    assert "error:" in captured.err


class _RecordingAdapter:
    def __init__(self, inner: ScriptedAdapter) -> None:
        self.inner = inner
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.inner.complete(request)


def test_cli_validate_adapter_error_fails_without_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "empty-fixtures"
    (fixtures / "default").mkdir(parents=True)
    runs_dir = _scripted_env(monkeypatch, tmp_path, fixtures)

    exit_code = main(["validate", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 1
    run_dir = _only_run_dir(runs_dir)
    conn = _connect(run_dir)
    try:
        run = _rows(conn, "SELECT * FROM runs")[0]
        assert run["status"] == "failed"
        assert run["error_code"] == "adapter_error"
        calls = _rows(conn, "SELECT * FROM model_calls")
        assert len(calls) == 1
        assert calls[0]["status"] == "failed"
        assert calls[0]["error_code"] == "adapter_error"
    finally:
        conn.close()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["event"] == "gate_result" and row["status"] == "adapter_error" for row in trace_rows
    )
    metrics_prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert 'status="adapter_error"' in metrics_prom
    assert 'code="adapter_error"' not in metrics_prom
    assert "adapter error" in captured.err


def test_cli_validate_stage_config_failure_creates_no_run_dir_and_redacts(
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
    exit_code = main(["validate", str(PINGPONG_DIR)])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert not runs_dir.exists()
    assert secret not in captured.out + captured.err
    assert "[REDACTED]" in captured.err


def test_cli_validate_finalization_failure_returns_nonzero_with_redacted_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "configured-secret-value"
    runs_dir = tmp_path / "runs"

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError(f"metrics write failed for {secret}")

    monkeypatch.setattr(stages, "write_metrics_files", _boom)
    config = FactoryConfig(
        model_mode="scripted",
        scenario="default",
        api_key=secret,
        runs_dir=runs_dir,
        scripted_fixtures_dir=REPO_ROOT / "fixtures" / "scripted",
    )

    exit_code = run_validate(PINGPONG_DIR, config=config)
    captured = capsys.readouterr()

    assert exit_code == 1
    assert secret not in captured.out + captured.err
    assert "[REDACTED]" in captured.err
    assert "run finalization failed" in captured.err
    run_dir = _only_run_dir(runs_dir)
    assert (run_dir / "trace.jsonl").is_file()


def test_cli_validate_redacts_configured_secret_in_prompt_and_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "configured-secret-value"
    private_ip = "10.20.30.40"
    bearer_secret = "abcdef1234567890"
    fixtures = tmp_path / "fixtures"
    _write_fixture(fixtures, "default", 1, {"findings": []})
    fixture_path = fixtures / "default" / "spec_gate" / "1.json"
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    payload["content"] = f"Authorization: Bearer {bearer_secret} at {private_ip} using {secret}"
    fixture_path.write_text(json.dumps(payload), encoding="utf-8")

    spec_dir = _copy_pingpong(tmp_path)
    spec_path = spec_dir / "spec.yaml"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8") + f"# {secret} appears in the spec\n",
        encoding="utf-8",
    )

    recording = _RecordingAdapter(ScriptedAdapter(fixtures))
    monkeypatch.setattr(
        stages,
        "make_model_adapter",
        lambda _config: (recording, "scripted"),
    )
    runs_dir = tmp_path / "runs"
    config = FactoryConfig(
        model_mode="scripted",
        scenario="default",
        api_key=secret,
        runs_dir=runs_dir,
        scripted_fixtures_dir=fixtures,
    )

    exit_code = run_validate(spec_dir, config=config)
    captured = capsys.readouterr()

    assert exit_code == 0
    assert secret not in captured.out + captured.err
    assert len(recording.requests) == 1
    for message in recording.requests[0].messages:
        assert secret not in message.content
    assert "[REDACTED]" in recording.requests[0].messages[1].content
    for path in sorted(runs_dir.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            for forbidden in (secret, private_ip, bearer_secret):
                assert forbidden.encode() not in data, f"leaked in {path}"
