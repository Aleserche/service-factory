from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from build_helpers import REPO_ROOT, bounded_prom_check
from factory_harness.redaction import scan_sensitive_text
from service_factory.publication import (
    PUBLISHED_RUN_FILES,
    replace_directory,
    require_clean_published_tree,
    scan_published_tree,
)

PUBLISHED_ROOT = REPO_ROOT / "docs" / "runs"
FAULTS_DIR = PUBLISHED_ROOT / "faults"
CONSECUTIVE_DIR = PUBLISHED_ROOT / "consecutive"
EXPECTED_SCENARIOS = {
    "fault-crash-resume": "crash_after_side_effect",
    "fault-duplicate-output": "duplicate_response",
    "fault-flaky-tool": "transient_failure",
}
FORBIDDEN_PROM = ("pingpong", "pingpong.pongs.v1", str(REPO_ROOT))


def _load_script(module_name: str, file_name: str) -> Any:
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = REPO_ROOT / "scripts" / file_name
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _report(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / "report.json").read_text(encoding="utf-8"))


def _metrics(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))


def _assert_published_run(run_dir: Path) -> None:
    assert sorted(path.name for path in run_dir.iterdir()) == sorted(PUBLISHED_RUN_FILES)
    report = _report(run_dir)
    assert report["overall"] == "pass"
    assert report["mode"] == "scripted"
    assert report["target"]["kind"] == "local"
    assert report["manual_edits"] == {"count": 0, "entries": []}
    assert [gate["gate_id"] for gate in report["gates"]] == [f"G{i}" for i in range(1, 10)]
    assert all(gate["status"] == "pass" for gate in report["gates"])
    metrics = _metrics(run_dir)
    assert metrics["status"] == "completed"
    for sample in metrics["harness_metrics"]["factory_harness_limit_hits_total"]["samples"]:
        assert float(sample["value"]) == 0.0
    max_wall = float(report["limits"].get("max_wall_clock_s", 2400))
    assert float(metrics["wall_clock_s"]) <= max_wall
    prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert report["run_id"] not in prom
    bounded_prom_check(prom, report["run_id"], FORBIDDEN_PROM)
    assert scan_sensitive_text(prom) == []


def test_published_tree_has_only_scripted_local_green_evidence_and_scans_clean() -> None:
    require_clean_published_tree(PUBLISHED_ROOT)
    assert scan_published_tree(PUBLISHED_ROOT) == []
    report_paths = sorted(
        path.relative_to(PUBLISHED_ROOT).as_posix() for path in PUBLISHED_ROOT.rglob("report.json")
    )
    assert report_paths == [
        "consecutive/run-1/report.json",
        "consecutive/run-2/report.json",
        "consecutive/run-3/report.json",
        "consecutive/run-4/report.json",
        "consecutive/run-5/report.json",
        "faults/fault-crash-resume/report.json",
        "faults/fault-duplicate-output/report.json",
        "faults/fault-flaky-tool/report.json",
        "pingpong/report.json",
    ]
    for relative in report_paths:
        _assert_published_run((PUBLISHED_ROOT / relative).parent)


def test_published_fault_suite_summary_aggregate_and_fault_evidence() -> None:
    summary = json.loads((FAULTS_DIR / "summary.json").read_text(encoding="utf-8"))
    assert summary["kind"] == "fault_suite"
    assert summary["overall"] == "pass"
    assert (summary["passed"], summary["total"]) == (3, 3)
    assert [item["scenario"] for item in summary["scenarios"]] == list(EXPECTED_SCENARIOS)
    assert all(item["status"] == "pass" for item in summary["scenarios"])

    run_ids: list[str] = []
    for scenario, expected_fault in EXPECTED_SCENARIOS.items():
        run_dir = FAULTS_DIR / scenario
        _assert_published_run(run_dir)
        report = _report(run_dir)
        run_ids.append(report["run_id"])
        metrics = _metrics(run_dir)
        samples = metrics["harness_metrics"]["factory_harness_fault_injections_total"]["samples"]
        assert any(
            sample["labels"].get("fault") == expected_fault and float(sample["value"]) >= 1.0
            for sample in samples
        ), scenario
        assert (
            metrics["harness_metrics"]["factory_harness_checkpoint_resumes_total"]["samples"]
            is not None
        )
    assert len(set(run_ids)) == 3

    aggregate = json.loads((FAULTS_DIR / "aggregate.json").read_text(encoding="utf-8"))
    assert aggregate["kind"] == "fault_suite"
    assert aggregate["run_count"] == 3
    assert len(aggregate["runs"]) == 3
    assert all(run["status"] == "completed" for run in aggregate["runs"])
    assert all(run["gates"].get("G9") == "pass" for run in aggregate["runs"])
    assert aggregate["trace_summary"]["total_events"] > 0
    aggregate_prom = (FAULTS_DIR / "aggregate.prom").read_text(encoding="utf-8")
    trace_summary = (FAULTS_DIR / "trace_summary.json").read_text(encoding="utf-8")
    aggregate_text = json.dumps(aggregate, sort_keys=True)
    summary_text = json.dumps(summary, sort_keys=True)
    for run_id in run_ids:
        assert run_id not in aggregate_text
        assert run_id not in aggregate_prom
        assert run_id not in trace_summary
        assert run_id not in summary_text
    bounded_prom_check(aggregate_prom, run_ids[0], FORBIDDEN_PROM)
    assert scan_sensitive_text(aggregate_text) == []
    assert scan_sensitive_text(aggregate_prom) == []
    assert scan_sensitive_text(trace_summary) == []


def test_published_consecutive_run_summary_aggregate_and_five_green_runs() -> None:
    summary = json.loads((CONSECUTIVE_DIR / "summary.json").read_text(encoding="utf-8"))
    assert summary["kind"] == "consecutive_runs"
    assert summary["overall"] == "pass"
    assert (summary["passed"], summary["total"]) == (5, 5)
    assert summary["manual_edits"] == 0
    assert [item["run"] for item in summary["runs"]] == [f"run-{i}" for i in range(1, 6)]

    run_ids: list[str] = []
    for index in range(1, 6):
        run_dir = CONSECUTIVE_DIR / f"run-{index}"
        _assert_published_run(run_dir)
        run_ids.append(_report(run_dir)["run_id"])
    assert len(set(run_ids)) == 5

    aggregate = json.loads((CONSECUTIVE_DIR / "aggregate.json").read_text(encoding="utf-8"))
    assert aggregate["kind"] == "consecutive_runs"
    assert aggregate["run_count"] == 5
    assert len(aggregate["runs"]) == 5
    assert all(run["status"] == "completed" for run in aggregate["runs"])
    assert all(run["gates"].get("G9") == "pass" for run in aggregate["runs"])
    assert aggregate["trace_summary"]["total_events"] > 0
    aggregate_prom = (CONSECUTIVE_DIR / "aggregate.prom").read_text(encoding="utf-8")
    trace_summary = (CONSECUTIVE_DIR / "trace_summary.json").read_text(encoding="utf-8")
    aggregate_text = json.dumps(aggregate, sort_keys=True)
    summary_text = json.dumps(summary, sort_keys=True)
    for run_id in run_ids:
        assert run_id not in aggregate_text
        assert run_id not in aggregate_prom
        assert run_id not in trace_summary
        assert run_id not in summary_text
    bounded_prom_check(aggregate_prom, run_ids[0], FORBIDDEN_PROM)
    assert scan_sensitive_text(aggregate_text) == []
    assert scan_sensitive_text(aggregate_prom) == []
    assert scan_sensitive_text(trace_summary) == []


def test_scan_published_script_passes_clean_and_fails_on_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scanner = _load_script("service_factory_scan_published_script", "scan_published.py")
    repo = tmp_path / "repo"
    clean = repo / "docs" / "runs" / "pingpong"
    clean.mkdir(parents=True)
    (clean / "report.json").write_text('{"overall": "pass"}\n', encoding="utf-8")
    assert scanner.main(["--repo-root", str(repo)]) == 0
    captured = capsys.readouterr()
    assert "scan: pass" in captured.out

    (clean / "bad.txt").write_text("api_key: supersecret12345\n", encoding="utf-8")
    assert scanner.main(["--repo-root", str(repo), "docs/runs"]) == 1
    captured = capsys.readouterr()
    assert "machine_path_detected" not in captured.out
    assert "secret_detected" in captured.out
    assert "supersecret12345" not in captured.out
    assert "scan: fail" in captured.out

    assert scanner.main(["--repo-root", str(repo), "docs/missing"]) == 2


def test_ci_workflow_runs_locked_check_and_eval_on_push_and_pr() -> None:
    path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    text = path.read_text(encoding="utf-8")
    assert "secrets." not in text
    workflow = yaml.safe_load(text)
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict)
    assert "push" in triggers and "pull_request" in triggers
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert len(jobs) == 1
    job = next(iter(jobs.values()))
    assert job["runs-on"] == "ubuntu-latest"
    assert int(job["timeout-minutes"]) <= 30
    steps = job["steps"]
    uses = [step.get("uses") for step in steps if step.get("uses")]
    assert "actions/checkout@v4" in uses
    assert any(isinstance(use, str) and use.startswith("astral-sh/setup-uv@") for use in uses)
    runs = [step["run"] for step in steps if step.get("run")]
    assert "uv python install 3.14" in runs
    assert "uv sync --locked" in runs
    assert "make check" in runs
    assert "make eval" in runs


def test_publish_script_env_strips_lab_values_and_detects_faults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "should-not-leak")
    monkeypatch.setenv("KAFKA_SASL_PASSWORD", "should-not-leak")
    monkeypatch.setenv("FACTORY_GITOPS_TOKEN", "should-not-leak")
    monkeypatch.setattr(sys, "path", list(sys.path))
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        module = importlib.import_module("publish_runs")
    finally:
        sys.path.remove(str(REPO_ROOT / "scripts"))
    env = module._offline_env(
        REPO_ROOT, tmp_path, kafka_bootstrap="127.0.0.1:1234", scenario="default"
    )
    assert env["FACTORY_MODEL_MODE"] == "scripted"
    assert env["FACTORY_TARGET"] == "local"
    assert env["FACTORY_SCENARIO"] == "default"
    assert env["FACTORY_RUNS_DIR"] == str(tmp_path)
    assert env["KAFKA_BOOTSTRAP_SERVERS"] == "127.0.0.1:1234"
    assert "should-not-leak" not in json.dumps(env)
    assert all(
        not key.startswith(("FACTORY_LLM_", "FACTORY_GITOPS_", "KAFKA_SASL_")) for key in env
    )
    metrics = {
        "harness_metrics": {
            "factory_harness_fault_injections_total": {
                "samples": [
                    {"labels": {"fault": "duplicate_response"}, "value": 1.0},
                    {"labels": {"fault": "transient_failure"}, "value": 0.0},
                ]
            }
        }
    }
    assert module._fault_families_fired(metrics, "duplicate_response") is True
    assert module._fault_families_fired(metrics, "transient_failure") is False


def test_replace_directory_rolls_back_on_swap_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import service_factory.publication as publication

    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "new.txt").write_text("new\n", encoding="utf-8")
    destination = tmp_path / "destination"
    destination.mkdir()
    (destination / "old.txt").write_text("old\n", encoding="utf-8")

    original_replace = publication.os.replace
    calls = 0

    def failing_replace(source: Any, target: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated swap failure")
        original_replace(source, target)

    monkeypatch.setattr(publication.os, "replace", failing_replace)
    with pytest.raises(OSError, match="simulated swap failure"):
        replace_directory(staged, destination)
    assert (destination / "old.txt").read_text(encoding="utf-8") == "old\n"
    assert not (destination / "new.txt").exists()
    assert (staged / "new.txt").read_text(encoding="utf-8") == "new\n"

    monkeypatch.setattr(publication.os, "replace", original_replace)
    replace_directory(staged, destination)
    assert (destination / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert not (destination / "old.txt").exists()
