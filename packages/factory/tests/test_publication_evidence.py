from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import shutil
import sys
from collections import Counter
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
import yaml
from build_helpers import REPO_ROOT, bounded_prom_check
from factory_harness.metrics import catalog
from factory_harness.redaction import scan_sensitive_text
from prometheus_client.parser import text_string_to_metric_families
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
_ALLOWED_LABEL_VALUES: dict[str, set[str]] = {
    "stage": set(catalog.STAGE_LABEL_VALUES),
    "outcome": (
        set(catalog.FLOW_OUTCOME_LABEL_VALUES)
        | set(catalog.RUN_OUTCOME_LABEL_VALUES)
        | set(catalog.MODEL_CALL_OUTCOME_LABEL_VALUES)
        | set(catalog.TOOL_OUTCOME_LABEL_VALUES)
    ),
    "adapter": set(catalog.ADAPTER_LABEL_VALUES),
    "direction": set(catalog.TOKEN_DIRECTION_LABEL_VALUES),
    "kind": set(catalog.CONTEXT_KIND_LABEL_VALUES),
    "limit": set(catalog.LIMIT_LABEL_VALUES),
    "status": set(catalog.MODEL_ERROR_STATUS_LABEL_VALUES),
    "mode": set(catalog.MODE_LABEL_VALUES),
    "decision": set(catalog.DECISION_LABEL_VALUES),
    "tool": set(catalog.TOOL_LABEL_VALUES),
    "fault": set(catalog.FAULT_LABEL_VALUES),
}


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


def _load_publish_module(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    return importlib.import_module("publish_runs")


def _report(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / "report.json").read_text(encoding="utf-8"))


def _metrics(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))


def _trace_records(run_dir: Path) -> list[dict[str, Any]]:
    text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert records, run_dir
    return records


def _assert_catalog_prom(prom_text: str, run_ids: list[str]) -> None:
    seen_families: set[str] = set()
    for family in text_string_to_metric_families(prom_text):
        name = f"{family.name}_total" if family.type == "counter" else family.name
        seen_families.add(name)
        spec = catalog.METRIC_FAMILIES.get(name)
        assert spec is not None, name
        allowed_keys = set(spec.labels) | ({"le"} if spec.kind == "histogram" else set())
        for sample in family.samples:
            for key, raw_value in sample.labels.items():
                assert key in allowed_keys, (name, key)
                value = str(raw_value)
                if key == "le":
                    assert value == "+Inf" or value.replace(".", "").isdigit(), (name, value)
                else:
                    assert value in _ALLOWED_LABEL_VALUES[key], (name, key, value)
    assert seen_families
    for run_id in run_ids:
        assert run_id not in prom_text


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
    assert metrics["run_id"] == report["run_id"]
    for sample in metrics["harness_metrics"]["factory_harness_limit_hits_total"]["samples"]:
        assert float(sample["value"]) == 0.0
    max_wall = float(report["limits"].get("max_wall_clock_s", 2400))
    assert float(metrics["wall_clock_s"]) <= max_wall
    records = _trace_records(run_dir)
    assert all(record["run_id"] == report["run_id"] for record in records)
    prom = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    bounded_prom_check(prom, report["run_id"], FORBIDDEN_PROM)
    _assert_catalog_prom(prom, [report["run_id"]])
    assert scan_sensitive_text(prom) == []


def _expected_aggregate_metrics(run_docs: list[dict[str, Any]]) -> dict[tuple[Any, ...], float]:
    expected: dict[tuple[Any, ...], float] = {}
    for document in run_docs:
        for family_name, family in document["harness_metrics"].items():
            spec = catalog.METRIC_FAMILIES[family_name]
            for sample in family["samples"]:
                key = (
                    family_name,
                    sample["name"],
                    tuple(sorted(sample["labels"].items())),
                )
                value = float(sample["value"])
                if spec.kind == "gauge":
                    expected[key] = max(expected.get(key, value), value)
                else:
                    expected[key] = expected.get(key, 0.0) + value
    return expected


def _actual_aggregate_metrics(
    aggregate: dict[str, Any],
) -> dict[tuple[Any, ...], float]:
    actual: dict[tuple[Any, ...], float] = {}
    for family_name, family in aggregate["harness_metrics"].items():
        for sample in family["samples"]:
            key = (
                family_name,
                sample["name"],
                tuple(sorted(sample["labels"].items())),
            )
            actual[key] = float(sample["value"])
    return actual


def _expected_trace_summary(run_dirs: list[Path]) -> dict[str, Any]:
    by_event: Counter[str] = Counter()
    by_stage: Counter[str] = Counter()
    by_status: Counter[str] = Counter()
    by_tool: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    total = 0
    event_values = {
        "stage_started",
        "model_request",
        "model_response",
        "tool_call",
        "tool_result",
        "gate_result",
        "approval",
        "transition",
        "limit",
        "resume",
        "fault",
    }
    stage_values = set(catalog.STAGE_LABEL_VALUES)
    tool_values = set(catalog.TOOL_LABEL_VALUES)
    status_values = {
        "pending",
        "running",
        "ok",
        "pass",
        "fail",
        "error",
        "rejected",
        "limit_exceeded",
        "duplicate",
        "reconciled",
        "completed",
        "failed",
        "approved_pending_builder",
        "rejected_by_human",
        "rejected_spec",
        "plan_failed",
        *catalog.FAULTS,
    }
    error_values = {
        "model_unavailable",
        "model_output_invalid",
        "plan_coverage_invalid",
        "semantic_review_invalid",
        "adapter_error",
        "tool_not_allowed",
        "tool_input_invalid",
        "tool_execution_error",
        "path_confinement",
        "protected_file_violation",
        "injected_tool_failure",
        "limit_exceeded",
        "gate_failed",
        "repeated_verifier_failure",
        "target_unavailable",
        "approval_digest_mismatch",
        "resume_state_invalid",
        "model_response_cache_mismatch",
    }

    def bounded(value: Any, allowed: set[str]) -> str:
        return value if isinstance(value, str) and value in allowed else "other"

    for run_dir in run_dirs:
        for record in _trace_records(run_dir):
            total += 1
            by_event[bounded(record.get("event"), event_values)] += 1
            by_stage[bounded(record.get("stage"), stage_values)] += 1
            by_status[bounded(record.get("status"), status_values)] += 1
            by_tool[bounded(record.get("tool"), tool_values)] += 1
            if record.get("error_code") is not None:
                errors[bounded(record.get("error_code"), error_values)] += 1
    return {
        "total_events": total,
        "by_event": dict(sorted(by_event.items())),
        "by_stage": dict(sorted(by_stage.items())),
        "by_status": dict(sorted(by_status.items())),
        "by_tool": dict(sorted(by_tool.items())),
        "by_error_code": dict(sorted(errors.items())),
    }


def _assert_aggregate_matches_runs(
    run_dirs: list[Path],
    aggregate: dict[str, Any],
    expected_kind: str,
) -> None:
    assert aggregate["kind"] == expected_kind
    assert aggregate["run_count"] == len(run_dirs)
    assert aggregate["trace_summary"] == _expected_trace_summary(run_dirs)
    assert len(aggregate["runs"]) == len(run_dirs)
    for run_dir, run_entry in zip(run_dirs, aggregate["runs"], strict=True):
        metrics = _metrics(run_dir)
        assert run_entry["status"] == metrics["status"] == "completed"
        assert run_entry["wall_clock_s"] == metrics["wall_clock_s"]
        expected_gates = {
            entry["gate_id"]: entry["status"]
            for entry in metrics["gate_results"]
            if isinstance(entry, dict) and isinstance(entry.get("gate_id"), str)
        }
        assert run_entry["gates"] == expected_gates
        assert all(expected_gates[f"G{i}"] == "pass" for i in range(1, 10))
        assert run_entry["trace_events"] == len(_trace_records(run_dir))
    expected = _expected_aggregate_metrics([_metrics(run_dir) for run_dir in run_dirs])
    actual = _actual_aggregate_metrics(aggregate)
    assert set(actual) == set(expected)
    for key, value in expected.items():
        assert actual[key] == pytest.approx(value), key


def _assert_summary_matches_runs(
    summary: dict[str, Any],
    run_dirs: list[Path],
    *,
    kind: str,
    root: Path,
) -> None:
    assert summary["kind"] == kind
    assert summary["overall"] == "pass"
    assert summary["passed"] == summary["total"] == len(run_dirs)
    items = summary["scenarios"] if kind == "fault_suite" else summary["runs"]
    assert len(items) == len(run_dirs)
    for item, run_dir in zip(items, run_dirs, strict=True):
        assert item["status"] == "pass"
        assert (root / item["report"]).resolve() == (run_dir / "report.json").resolve()
        assert (root / item["metrics"]).resolve() == (run_dir / "metrics.json").resolve()
        assert (root / item["report"]).is_file()
        assert (root / item["metrics"]).is_file()
        report = _report(run_dir)
        assert report["overall"] == "pass"
        assert report["manual_edits"]["count"] == 0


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
    fault_run_dirs = [FAULTS_DIR / scenario for scenario in EXPECTED_SCENARIOS]
    _assert_summary_matches_runs(summary, fault_run_dirs, kind="fault_suite", root=FAULTS_DIR)
    assert [item["scenario"] for item in summary["scenarios"]] == list(EXPECTED_SCENARIOS)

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
        resume_samples = metrics["harness_metrics"]["factory_harness_checkpoint_resumes_total"][
            "samples"
        ]
        resume_value = sum(
            float(sample["value"])
            for sample in resume_samples
            if sample["labels"].get("stage") == "builder"
        )
        if scenario == "fault-crash-resume":
            assert resume_value >= 1.0
            assert (
                metrics["harness_metrics"]["factory_harness_pending_reconciliations_total"][
                    "samples"
                ]
                is not None
            )
        else:
            assert resume_value >= 0.0
    assert len(set(run_ids)) == 3

    aggregate = json.loads((FAULTS_DIR / "aggregate.json").read_text(encoding="utf-8"))
    _assert_aggregate_matches_runs(fault_run_dirs, aggregate, "fault_suite")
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
    _assert_catalog_prom(aggregate_prom, run_ids)
    assert scan_sensitive_text(aggregate_text) == []
    assert scan_sensitive_text(aggregate_prom) == []
    assert scan_sensitive_text(trace_summary) == []


def test_published_consecutive_run_summary_aggregate_and_five_green_runs() -> None:
    summary = json.loads((CONSECUTIVE_DIR / "summary.json").read_text(encoding="utf-8"))
    consecutive_run_dirs = [CONSECUTIVE_DIR / f"run-{index}" for index in range(1, 6)]
    _assert_summary_matches_runs(
        summary, consecutive_run_dirs, kind="consecutive_runs", root=CONSECUTIVE_DIR
    )
    assert summary["manual_edits"] == 0
    assert [item["run"] for item in summary["runs"]] == [f"run-{i}" for i in range(1, 6)]

    run_ids: list[str] = []
    for run_dir in consecutive_run_dirs:
        _assert_published_run(run_dir)
        run_ids.append(_report(run_dir)["run_id"])
    assert len(set(run_ids)) == 5

    aggregate = json.loads((CONSECUTIVE_DIR / "aggregate.json").read_text(encoding="utf-8"))
    _assert_aggregate_matches_runs(consecutive_run_dirs, aggregate, "consecutive_runs")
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
    _assert_catalog_prom(aggregate_prom, run_ids)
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


def test_published_tree_scan_detects_sensitive_filename_without_leaking(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scanner = _load_script("service_factory_scan_published_script", "scan_published.py")
    repo = tmp_path / "repo"
    tree = repo / "docs" / "runs"
    tree.mkdir(parents=True)
    (tree / "api_key_supersecret12345.txt").write_text("clean\n", encoding="utf-8")
    findings = scan_published_tree(tree)
    assert [finding.code for finding in findings] == ["secret_filename_detected"]
    assert findings[0].path == "<redacted-path>"
    assert "supersecret12345" not in findings[0].format()
    assert scanner.main(["--repo-root", str(repo), "docs/runs"]) == 1
    captured = capsys.readouterr()
    assert "secret_filename_detected" in captured.out
    assert "supersecret12345" not in captured.out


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
    checkout = next(step for step in steps if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["persist-credentials"] is False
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
    module = _load_publish_module(monkeypatch)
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


def test_publish_all_aborts_without_touching_docs_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load_publish_module(monkeypatch)
    repo = tmp_path / "repo"
    (repo / "approvals").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "approvals" / "pingpong-demo.json", repo / "approvals")
    (repo / "docs" / "runs" / "pingpong").mkdir(parents=True)
    sentinel = repo / "docs" / "runs" / "pingpong" / "report.md"
    sentinel.write_text("old-evidence\n", encoding="utf-8")
    demo_run = tmp_path / "valid-run"
    shutil.copytree(PUBLISHED_ROOT / "pingpong", demo_run)

    @contextlib.contextmanager
    def fake_broker() -> Generator[str]:
        yield "127.0.0.1:1"

    monkeypatch.setattr(module, "_kafka_broker", fake_broker)
    monkeypatch.setattr(module, "_run_demo", lambda *args, **kwargs: {"run_dir": demo_run})

    bad_demo_run = tmp_path / "bad-demo-run"
    shutil.copytree(PUBLISHED_ROOT / "pingpong", bad_demo_run)
    bad_metrics = json.loads((bad_demo_run / "metrics.json").read_text(encoding="utf-8"))
    bad_metrics["status"] = "failed"
    (bad_demo_run / "metrics.json").write_text(json.dumps(bad_metrics), encoding="utf-8")
    monkeypatch.setattr(module, "_run_demo", lambda *args, **kwargs: {"run_dir": bad_demo_run})
    with pytest.raises(module.PublishError, match="metrics status is not completed"):
        module.publish_all(repo)
    assert sentinel.read_text(encoding="utf-8") == "old-evidence\n"
    assert sorted(path.name for path in (repo / "docs").iterdir()) == ["runs"]
    monkeypatch.setattr(module, "_run_demo", lambda *args, **kwargs: {"run_dir": demo_run})

    def failing_execute(*args: Any, **kwargs: Any) -> Path:
        raise module.PublishError("simulated fault run failure")

    monkeypatch.setattr(module, "_execute_run", failing_execute)
    with pytest.raises(module.PublishError, match="simulated fault run failure"):
        module.publish_all(repo)
    assert sentinel.read_text(encoding="utf-8") == "old-evidence\n"
    assert sorted(path.name for path in (repo / "docs").iterdir()) == ["runs"]

    def no_fault_metric_execute(*args: Any, **kwargs: Any) -> Path:
        return demo_run

    monkeypatch.setattr(module, "_execute_run", no_fault_metric_execute)
    with pytest.raises(module.PublishError, match="did not record injected fault"):
        module.publish_all(repo)
    assert sentinel.read_text(encoding="utf-8") == "old-evidence\n"
    assert sorted(path.name for path in (repo / "docs").iterdir()) == ["runs"]

    (repo / "approvals" / "pingpong-demo.json").unlink()
    with pytest.raises(module.PublishError, match="approval fixture is missing"):
        module.publish_all(repo)
    assert sentinel.read_text(encoding="utf-8") == "old-evidence\n"


def test_validate_run_rejects_bad_metrics_status_and_limit_hits(tmp_path: Path) -> None:
    module = _load_publish_module(pytest.MonkeyPatch())
    valid = tmp_path / "valid"
    shutil.copytree(PUBLISHED_ROOT / "pingpong", valid)
    assert module._validate_run(valid)["status"] == "completed"

    failed_status = tmp_path / "failed-status"
    shutil.copytree(PUBLISHED_ROOT / "pingpong", failed_status)
    bad_metrics = json.loads((failed_status / "metrics.json").read_text(encoding="utf-8"))
    bad_metrics["status"] = "failed"
    (failed_status / "metrics.json").write_text(json.dumps(bad_metrics), encoding="utf-8")
    with pytest.raises(module.PublishError, match="metrics status is not completed"):
        module._validate_run(failed_status)

    limit_hit = tmp_path / "limit-hit"
    shutil.copytree(PUBLISHED_ROOT / "pingpong", limit_hit)
    limited = json.loads((limit_hit / "metrics.json").read_text(encoding="utf-8"))
    limited["harness_metrics"]["factory_harness_limit_hits_total"]["samples"][0]["value"] = 1.0
    (limit_hit / "metrics.json").write_text(json.dumps(limited), encoding="utf-8")
    with pytest.raises(module.PublishError, match="hit a configured limit"):
        module._validate_run(limit_hit)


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
