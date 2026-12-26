from __future__ import annotations

import json
from pathlib import Path

import pytest
from build_helpers import (
    PINGPONG_DIR,
    REPO_ROOT,
    approve,
    bounded_prom_check,
    clean_factory_env,
    resume,
    start_paused_run,
)
from factory_harness.metrics import aggregate_run_metrics, write_aggregate_files
from factory_harness.redaction import scan_sensitive_text


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def test_five_consecutive_scripted_local_target_runs_are_green(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dirs: list[Path] = []
    run_ids: list[str] = []
    for index in range(5):
        run_dir, run_id = start_paused_run(
            monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="default"
        )
        approve(run_id, capsys)
        code, out, err = resume(
            run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
        )
        assert code == 0, (index, out, err)
        report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        assert report["overall"] == "pass", index
        assert report["target"]["kind"] == "local"
        assert report["manual_edits"] == {"count": 0, "entries": []}
        assert [gate["gate_id"] for gate in report["gates"]] == [
            "G1",
            "G2",
            "G3",
            "G4",
            "G5",
            "G6",
            "G7",
            "G8",
            "G9",
        ]
        assert all(gate["status"] == "pass" for gate in report["gates"]), index
        assert (run_dir / "metrics.json").is_file()
        assert (run_dir / "metrics.prom").is_file()
        assert (run_dir / "trace.jsonl").is_file()
        run_dirs.append(run_dir)
        run_ids.append(run_id)

    assert len(set(run_ids)) == 5
    aggregate = aggregate_run_metrics(run_dirs, kind="consecutive_runs")
    assert aggregate["run_count"] == 5
    assert all(run["status"] == "completed" for run in aggregate["runs"])
    assert all(run["gates"].get("G9") == "pass" for run in aggregate["runs"])
    assert aggregate["trace_summary"]["total_events"] > 0
    aggregate_text = json.dumps(aggregate, sort_keys=True)
    for run_id in run_ids:
        assert run_id not in aggregate_text
    assert scan_sensitive_text(aggregate_text) == []
    out_dir = tmp_path / "aggregate"
    json_path, prom_path, trace_path = write_aggregate_files(
        out_dir, run_dirs, kind="consecutive_runs"
    )
    assert json_path.is_file() and prom_path.is_file() and trace_path.is_file()
    prom_text = prom_path.read_text(encoding="utf-8")
    bounded_prom_check(prom_text, run_ids[0], ("pingpong", "pingpong.pongs.v1"))
    for run_id in run_ids:
        assert run_id not in prom_text
        assert run_id not in json_path.read_text(encoding="utf-8")
    assert scan_sensitive_text(prom_text) == []
    assert scan_sensitive_text(json_path.read_text(encoding="utf-8")) == []
    assert str(REPO_ROOT) not in prom_text
