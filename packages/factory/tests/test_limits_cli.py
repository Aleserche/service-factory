from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from service_factory.cli import main

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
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


def _write_fixture(fixtures_dir: Path, scenario: str, index: int, structured: Any) -> None:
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


def test_cli_validate_limit_exceeded_stops_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_text = (REPO_ROOT / "config" / "factory.toml").read_text(encoding="utf-8")
    old_block = "[limits.stages.spec_gate]\nmax_calls = 3"
    assert old_block in config_text
    config_path = tmp_path / "factory.toml"
    config_path.write_text(
        config_text.replace(old_block, "[limits.stages.spec_gate]\nmax_calls = 1", 1),
        encoding="utf-8",
    )

    fixtures = tmp_path / "fixtures"
    scenario = "limit"
    for index in (1, 2, 3):
        _write_fixture(fixtures, scenario, index, {"findings": "not-a-list"})
    spec_dir = tmp_path / "spec"
    shutil.copytree(PINGPONG_DIR, spec_dir)
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_CONFIG", str(config_path))
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(fixtures))
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))

    exit_code = main(["validate", str(spec_dir)])
    capsys.readouterr()

    assert exit_code == 1
    run_dirs = sorted(path for path in runs_dir.iterdir() if path.is_dir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    assert (run_dir / "state.sqlite3").is_file()
    assert (run_dir / "trace.jsonl").is_file()
    assert (run_dir / "metrics.json").is_file()
    assert (run_dir / "metrics.prom").is_file()

    conn = sqlite3.connect(run_dir / "state.sqlite3")
    conn.row_factory = sqlite3.Row
    try:
        run = dict(conn.execute("SELECT * FROM runs").fetchone())
        assert run["status"] == "limit_exceeded"
        assert run["error_code"] == "limit_exceeded"
        calls = [dict(row) for row in conn.execute("SELECT * FROM model_calls").fetchall()]
        assert len(calls) == 1
        assert calls[0]["status"] == "committed"
        artifacts = [dict(row) for row in conn.execute("SELECT * FROM artifacts").fetchall()]
        assert artifacts == []
    finally:
        conn.close()
    assert not (run_dir / "artifacts" / "spec_gate" / "validation_verdict.json").exists()

    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        row["event"] == "limit"
        and row["status"] == "limit_exceeded"
        and row["error_code"] == "limit_exceeded"
        for row in trace_rows
    )
    assert any(
        row["event"] == "gate_result" and row["status"] == "limit_exceeded" for row in trace_rows
    )

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "limit_exceeded"
    harness = metrics_doc["harness_metrics"]

    def _sample(family: str, **labels: str) -> float:
        for sample in harness[family]["samples"]:
            if sample["labels"] == labels:
                return float(sample["value"])
        raise AssertionError(f"sample not found: {family} {labels}")

    assert _sample("factory_harness_limit_hits_total", limit="iterations") >= 1.0
    assert _sample("factory_harness_runs_total", mode="scripted", outcome="limit_exceeded") == 1.0
    assert (
        _sample(
            "factory_harness_stage_runs_total",
            stage="spec_gate",
            outcome="limit_exceeded",
        )
        == 1.0
    )
