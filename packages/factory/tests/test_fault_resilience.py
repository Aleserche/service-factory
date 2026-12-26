from __future__ import annotations

import json
from pathlib import Path
from typing import NoReturn

import factory_harness.faults.controller as faults_controller_module
import pytest
from build_helpers import (
    PINGPONG_DIR,
    REPO_ROOT,
    StaticReleaseTarget,
    approve,
    bounded_prom_check,
    clean_factory_env,
    connect,
    metric_value,
    resume,
    rows,
    run_row,
    start_paused_run,
)
from factory_harness.faults import InjectedCrash
from factory_harness.redaction import scan_sensitive_text
from service_factory.pipeline import resume as resume_module


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def _raise_crash() -> NoReturn:
    raise InjectedCrash()


def _static_target(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
    )


@pytest.mark.docker
def test_fault_crash_resume_completes_green_without_duplicate_side_effect(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(faults_controller_module, "_default_crash_handler", _raise_crash)
    run_dir, run_id = start_paused_run(
        monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="fault-crash-resume"
    )
    approve(run_id, capsys)
    _static_target(monkeypatch)

    with pytest.raises(InjectedCrash):
        resume(run_id, capsys)
    capsys.readouterr()
    crashed = run_row(run_dir, run_id)
    assert crashed["status"] == "running"
    assert crashed["next_stage"] == "builder"
    conn = connect(run_dir)
    try:
        tool_rows = rows(conn, "SELECT * FROM tool_calls ORDER BY id")
    finally:
        conn.close()
    assert [(row["tool_name"], row["status"]) for row in tool_rows] == [("write_file", "pending")]
    first_path = run_dir / "workspace" / "pingpong" / "src" / "pingpong" / "domain" / "__init__.py"
    assert first_path.is_file()

    code, out, err = resume(run_id, capsys)
    assert code == 0, (out, err)
    assert "status: completed" in out
    assert run_row(run_dir, run_id)["status"] == "completed"
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert report["overall"] == "pass"
    assert {gate["gate_id"]: gate["status"] for gate in report["gates"]} == {
        "G1": "pass",
        "G2": "pass",
        "G3": "pass",
        "G4": "pass",
        "G5": "pass",
        "G6": "pass",
        "G7": "pass",
        "G8": "pass",
        "G9": "pass",
    }
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        metric_value(
            metrics,
            "factory_harness_fault_injections_total",
            stage="builder",
            fault="crash_after_side_effect",
        )
        == 1.0
    )
    assert metric_value(metrics, "factory_harness_checkpoint_resumes_total", stage="builder") >= 1.0
    assert (
        metric_value(
            metrics,
            "factory_harness_pending_reconciliations_total",
            stage="builder",
            tool="write_file",
        )
        == 1.0
    )
    conn = connect(run_dir)
    try:
        tool_rows = rows(conn, "SELECT tool_name, status FROM tool_calls ORDER BY id")
    finally:
        conn.close()
    write_rows = [row for row in tool_rows if row["tool_name"] == "write_file"]
    assert len(write_rows) == 7
    assert all(row["status"] == "committed" for row in write_rows)
    assert first_path.read_text(encoding="utf-8").startswith('"""Domain layer."""')
    trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    assert '"event":"fault"' in trace_text
    assert '"event":"resume"' in trace_text
    assert scan_sensitive_text(trace_text) == []
    assert scan_sensitive_text((run_dir / "report.json").read_text(encoding="utf-8")) == []
    assert scan_sensitive_text((run_dir / "metrics.prom").read_text(encoding="utf-8")) == []
    bounded_prom_check(
        (run_dir / "metrics.prom").read_text(encoding="utf-8"),
        run_id,
        ("pingpong", "pingpong.pongs.v1", str(REPO_ROOT)),
    )


@pytest.mark.docker
def test_fault_duplicate_model_output_is_suppressed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(
        monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="fault-duplicate-output"
    )
    approve(run_id, capsys)
    _static_target(monkeypatch)
    code, out, err = resume(run_id, capsys)
    assert code == 0, (out, err)
    assert run_row(run_dir, run_id)["status"] == "completed"
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert report["overall"] == "pass"
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        metric_value(
            metrics,
            "factory_harness_fault_injections_total",
            stage="builder",
            fault="duplicate_response",
        )
        == 1.0
    )
    assert (
        metric_value(
            metrics,
            "factory_harness_duplicate_suppressions_total",
            stage="builder",
            tool="write_file",
        )
        == 7.0
    )
    conn = connect(run_dir)
    try:
        ledger = rows(conn, "SELECT tool_name, status FROM tool_calls ORDER BY id")
    finally:
        conn.close()
    assert [row for row in ledger if row["tool_name"] == "write_file"].__len__() == 7
    assert all(row["status"] == "committed" for row in ledger)
    assert (
        run_dir / "workspace" / "pingpong" / "src" / "pingpong" / "domain" / "ping.py"
    ).is_file()


@pytest.mark.docker
def test_fault_flaky_tool_is_repaired_within_limits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(
        monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="fault-flaky-tool"
    )
    approve(run_id, capsys)
    _static_target(monkeypatch)
    code, out, err = resume(run_id, capsys)
    assert code == 0, (out, err)
    assert run_row(run_dir, run_id)["status"] == "completed"
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert report["overall"] == "pass"
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        metric_value(
            metrics,
            "factory_harness_fault_injections_total",
            stage="builder",
            fault="transient_failure",
        )
        == 1.0
    )
    assert (
        metric_value(
            metrics,
            "factory_harness_tool_calls_total",
            stage="builder",
            tool="write_file",
            outcome="error",
        )
        == 1.0
    )
    assert (
        metric_value(
            metrics,
            "factory_harness_tool_calls_total",
            stage="builder",
            tool="write_file",
            outcome="success",
        )
        == 7.0
    )
    conn = connect(run_dir)
    try:
        ledger = rows(conn, "SELECT tool_name, status, error_code FROM tool_calls ORDER BY id")
    finally:
        conn.close()
    assert [
        (row["status"], row["error_code"]) for row in ledger if row["tool_name"] == "write_file"
    ] == [("committed", None)] * 7
    assert (
        run_dir / "workspace" / "pingpong" / "src" / "pingpong" / "domain" / "__init__.py"
    ).is_file()


def test_invalid_fault_plan_fails_closed_before_generation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fixtures = tmp_path / "fixtures"
    (fixtures / "faults").mkdir(parents=True)
    (fixtures / "scripted" / "bad").mkdir(parents=True)
    (fixtures / "faults" / "bad.yaml").write_text(
        "version: '1'\nscenario: bad\nunknown_field: true\n", encoding="utf-8"
    )
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(fixtures / "scripted"))
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("FACTORY_SCENARIO", "bad")
    from service_factory.cli import main

    code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()
    assert code == 2
    assert "fault_plan_invalid" in captured.err
    assert not runs_dir.exists() or not any(path.is_dir() for path in runs_dir.iterdir())


@pytest.mark.docker
def test_fault_verifier_repair_resumes_cached_model_calls_and_pending_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(faults_controller_module, "_default_crash_handler", _raise_crash)
    run_dir, run_id = start_paused_run(
        monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="fault-verifier-resume"
    )
    approve(run_id, capsys)
    _static_target(monkeypatch)
    with pytest.raises(InjectedCrash):
        resume(run_id, capsys)
    capsys.readouterr()
    crashed = run_row(run_dir, run_id)
    assert crashed["status"] == "running"
    assert crashed["next_stage"] == "verifier_repair"
    conn = connect(run_dir)
    try:
        model_rows = rows(
            conn,
            "SELECT stage, model_call_index, status FROM model_calls "
            "WHERE stage = 'verifier_repair' ORDER BY model_call_index",
        )
        pending_tools = rows(
            conn,
            "SELECT stage, tool_name, status FROM tool_calls "
            "WHERE stage = 'verifier_repair' ORDER BY id",
        )
        builder_model_rows = rows(
            conn,
            "SELECT * FROM model_calls WHERE stage = 'builder' ORDER BY id",
        )
        builder_tool_rows = rows(
            conn,
            "SELECT * FROM tool_calls WHERE stage = 'builder' ORDER BY id",
        )
        builder_trace = rows(
            conn,
            "SELECT * FROM trace_events WHERE stage = 'builder' ORDER BY id",
        )
        verifier_started_before = len(
            rows(
                conn,
                "SELECT * FROM trace_events "
                "WHERE stage = 'verifier_repair' AND event = 'stage_started'",
            )
        )
    finally:
        conn.close()
    assert [(row["model_call_index"], row["status"]) for row in model_rows] == [(1, "committed")]
    assert [(row["tool_name"], row["status"]) for row in pending_tools] == [
        ("write_file", "pending")
    ]

    # Budget exactly two builder calls and two verifier calls, including replay.
    assert len(builder_model_rows) == 2
    config = tmp_path / "tight-resume.toml"
    config.write_text("[limits]\nmax_iterations = 4\n", encoding="utf-8")
    monkeypatch.setenv("FACTORY_CONFIG", str(config))
    code, out, err = resume(run_id, capsys)
    assert code == 0, (out, err)
    assert run_row(run_dir, run_id)["status"] == "completed"
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert report["overall"] == "pass"
    conn = connect(run_dir)
    try:
        model_rows = rows(
            conn,
            "SELECT model_call_index, status FROM model_calls "
            "WHERE stage = 'verifier_repair' ORDER BY model_call_index",
        )
        tool_rows = rows(
            conn,
            "SELECT tool_name, status FROM tool_calls WHERE stage = 'verifier_repair' ORDER BY id",
        )
        builder_model_rows_after = rows(
            conn,
            "SELECT * FROM model_calls WHERE stage = 'builder' ORDER BY id",
        )
        builder_tool_rows_after = rows(
            conn,
            "SELECT * FROM tool_calls WHERE stage = 'builder' ORDER BY id",
        )
        builder_trace_after = rows(
            conn,
            "SELECT * FROM trace_events WHERE stage = 'builder' ORDER BY id",
        )
        verifier_started_after = len(
            rows(
                conn,
                "SELECT * FROM trace_events "
                "WHERE stage = 'verifier_repair' AND event = 'stage_started'",
            )
        )
    finally:
        conn.close()
    assert builder_model_rows_after == builder_model_rows
    assert builder_tool_rows_after == builder_tool_rows
    assert builder_trace_after == builder_trace
    assert verifier_started_after == verifier_started_before + 1
    assert [(row["model_call_index"], row["status"]) for row in model_rows] == [
        (1, "committed"),
        (2, "committed"),
    ]
    assert [(row["tool_name"], row["status"]) for row in tool_rows] == [
        ("write_file", "committed"),
        ("finish_stage", "committed"),
    ]
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        metric_value(
            metrics,
            "factory_harness_fault_injections_total",
            stage="verifier_repair",
            fault="crash_before_execute",
        )
        == 1.0
    )
    assert (
        metric_value(
            metrics,
            "factory_harness_pending_reconciliations_total",
            stage="verifier_repair",
            tool="write_file",
        )
        == 1.0
    )


@pytest.mark.docker
def test_fault_suite_three_scenarios_pass_and_aggregate_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from factory_harness.metrics import aggregate_run_metrics, write_aggregate_files

    monkeypatch.setattr(faults_controller_module, "_default_crash_handler", _raise_crash)
    _static_target(monkeypatch)
    scenarios = ("fault-crash-resume", "fault-duplicate-output", "fault-flaky-tool")
    run_dirs: list[Path] = []
    for scenario in scenarios:
        run_dir, run_id = start_paused_run(
            monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario=scenario
        )
        approve(run_id, capsys)
        if scenario == "fault-crash-resume":
            with pytest.raises(InjectedCrash):
                resume(run_id, capsys)
            capsys.readouterr()
        code, out, err = resume(run_id, capsys)
        assert code == 0, (scenario, out, err)
        report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        assert report["overall"] == "pass", scenario
        assert report["manual_edits"]["count"] == 0, scenario
        run_dirs.append(run_dir)

    assert len(run_dirs) == 3
    aggregate = aggregate_run_metrics(run_dirs, kind="fault_suite")
    assert aggregate["run_count"] == 3
    assert all(run["status"] == "completed" for run in aggregate["runs"])
    assert all(run["gates"].get("G9") == "pass" for run in aggregate["runs"])
    assert aggregate["trace_summary"]["total_events"] > 0
    fault_total = sum(
        float(sample["value"])
        for sample in aggregate["harness_metrics"]["factory_harness_fault_injections_total"][
            "samples"
        ]
    )
    assert fault_total >= 3.0
    run_ids = [run_dir.name for run_dir in run_dirs]
    aggregate_text = json.dumps(aggregate, sort_keys=True)
    for run_id in run_ids:
        assert run_id not in aggregate_text
    assert scan_sensitive_text(aggregate_text) == []

    json_path, prom_path, trace_path = write_aggregate_files(
        tmp_path / "aggregate", run_dirs, kind="fault_suite"
    )
    assert json_path.is_file() and prom_path.is_file() and trace_path.is_file()
    prom_text = prom_path.read_text(encoding="utf-8")
    for run_id in run_ids:
        assert run_id not in prom_text
        assert run_id not in json_path.read_text(encoding="utf-8")
    bounded_prom_check(prom_text, run_ids[0], ("pingpong", "pingpong.pongs.v1", str(REPO_ROOT)))
    assert scan_sensitive_text(prom_text) == []
    assert scan_sensitive_text(trace_path.read_text(encoding="utf-8")) == []


def test_unknown_scripted_scenario_fails_closed_before_run_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(REPO_ROOT / "fixtures" / "scripted"))
    monkeypatch.setenv("FACTORY_SCENARIO", "fault-typo")
    from service_factory.cli import main

    code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()
    assert code == 2
    assert "fault_scenario_invalid" in captured.err
    assert not runs_dir.exists() or not any(path.is_dir() for path in runs_dir.iterdir())


def test_fault_plan_in_live_mode_fails_closed_before_network_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fixtures = tmp_path / "fixtures"
    (fixtures / "faults").mkdir(parents=True)
    (fixtures / "faults" / "default.yaml").write_text(
        "version: '1'\nscenario: default\n"
        "model_faults:\n  - kind: duplicate_response\n    stage: builder\n    call_index: 2\n",
        encoding="utf-8",
    )
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(fixtures / "scripted"))
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORY_SCENARIO", "default")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "stub-model")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    from service_factory.cli import main

    code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()
    assert code == 2
    assert "fault_plan_invalid" in captured.err
    assert not runs_dir.exists() or not any(path.is_dir() for path in runs_dir.iterdir())
