from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from factory_harness.trace import TRACE_FIELDS
from service_factory.cli import main

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
SCRIPTED_FIXTURES = REPO_ROOT / "fixtures" / "scripted" / "default"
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
API_KEY = "live-smoke-secret-value"


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def _structured(name: str) -> dict[str, Any]:
    payload = json.loads((SCRIPTED_FIXTURES / name / "1.json").read_text(encoding="utf-8"))
    return payload["structured"]


@contextmanager
def _live_stub() -> Generator[tuple[str, list[dict[str, Any]]]]:
    spec_gate = _structured("spec_gate")
    planner = _structured("planner")
    calls: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            schema = (body.get("response_format") or {}).get("json_schema", {}).get("schema", {})
            properties = set((schema.get("properties") or {}).keys())
            stage = "spec_gate" if "findings" in properties else "planner"
            calls.append(
                {
                    "path": self.path,
                    "model": body.get("model"),
                    "authorization": self.headers.get("Authorization"),
                    "stage": stage,
                    "has_response_format": "response_format" in body,
                }
            )
            structured = spec_gate if stage == "spec_gate" else planner
            payload = json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(structured),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 5},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = server.server_address
        host, port = str(address[0]), int(address[1])
        yield f"http://{host}:{port}/v1", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _run_dirs(runs_dir: Path) -> list[Path]:
    return sorted(path for path in runs_dir.iterdir() if path.is_dir())


def _run_id_from_output(output: str) -> str:
    for line in output.splitlines():
        if line.startswith("run_id: "):
            return line.split(": ", 1)[1]
    raise AssertionError(f"run_id missing from output: {output!r}")


def test_live_openai_compatible_mode_runs_validate_run_and_approval_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    with _live_stub() as (base_url, calls):
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
        monkeypatch.setenv("FACTORY_LLM_MODEL", "stub-alias")
        monkeypatch.setenv("FACTORY_LLM_BASE_URL", base_url)
        monkeypatch.setenv("FACTORY_LLM_API_KEY", API_KEY)

        validate_code = main(["validate", str(PINGPONG_DIR)])
        validate_output = capsys.readouterr()
        run_code = main(["run", str(PINGPONG_DIR)])
        run_output = capsys.readouterr()
        assert run_code == 0, run_output
        run_id = _run_id_from_output(run_output.out)
        approve_code = main(["approve", run_id, "--by", "LiveApprover", "--note", "live ok"])
        approve_output = capsys.readouterr()

    assert validate_code == 0, validate_output
    assert "status: pass" in validate_output.out
    assert run_code == 0
    assert "status: paused_for_approval" in run_output.out
    assert "next_stage: human_gate" in run_output.out
    assert approve_code == 0, approve_output
    assert "status: approved_pending_builder" in approve_output.out

    assert [call["stage"] for call in calls] == ["spec_gate", "spec_gate", "planner"]
    assert all(call["path"] == "/v1/chat/completions" for call in calls)
    assert all(call["model"] == "stub-alias" for call in calls)
    assert all(call["authorization"] == f"Bearer {API_KEY}" for call in calls)
    assert all(call["has_response_format"] is True for call in calls)

    run_dirs = _run_dirs(runs_dir)
    assert len(run_dirs) == 2
    run_dir = runs_dir / run_id
    conn = sqlite3.connect(run_dir / "state.sqlite3")
    conn.row_factory = sqlite3.Row
    try:
        run = dict(conn.execute("SELECT * FROM runs").fetchone())
        assert run["status"] == "approved_pending_builder"
        assert run["next_stage"] == "builder"
        assert run["mode"] == "live"
        assert run["error_code"] is None
        artifacts = [
            (row["stage"], row["artifact_type"])
            for row in conn.execute("SELECT * FROM artifacts ORDER BY id")
        ]
        assert artifacts == [
            ("spec_gate", "validation_verdict"),
            ("spec_gate", "normalized_spec"),
            ("planner", "plan"),
            ("planner", "dod_preview"),
            ("human_gate", "approval_record"),
        ]
        approval = dict(conn.execute("SELECT * FROM approvals ORDER BY id").fetchone())
        assert approval["decision"] == "yes"
        assert approval["approver"] == "LiveApprover"
        config_json = run["config_json"]
        assert API_KEY not in config_json
        assert "127.0.0.1" not in config_json
    finally:
        conn.close()

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["mode"] == "live"
    assert metrics_doc["status"] == "approved_pending_builder"
    samples = metrics_doc["harness_metrics"]["factory_harness_model_calls_total"]["samples"]
    assert {
        (sample["labels"]["stage"], sample["labels"]["adapter"], sample["labels"]["outcome"])
        for sample in samples
        if sample["value"] > 0.0
    } == {
        ("spec_gate", "openai_compatible", "success"),
        ("planner", "openai_compatible", "success"),
    }
    assert all(sample["value"] in {0.0, 1.0} for sample in samples)
    assert (run_dir / "metrics.prom").is_file()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert trace_rows
    assert all(tuple(row) == TRACE_FIELDS for row in trace_rows)

    combined_output = validate_output.out + validate_output.err + run_output.out + run_output.err
    assert API_KEY not in combined_output
    for path in sorted(runs_dir.rglob("*")):
        if path.is_file():
            assert API_KEY.encode() not in path.read_bytes(), f"secret leaked in {path}"
