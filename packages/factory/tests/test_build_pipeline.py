from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal

import pytest
from build_helpers import (
    ECHO_CHAIN_DIR,
    FACTORY_CONFIG_PATH,
    PINGPONG_DIR,
    REPO_ROOT,
    StaticReleaseTarget,
    approve,
    artifact_paths,
    artifact_payload,
    bounded_prom_check,
    clean_factory_env,
    configure_scripted,
    connect,
    execute_sql,
    metric_value,
    resume,
    rows,
    run_row,
    start_paused_run,
    state_snapshot,
)
from factory_harness.digests import canonical_json, sha256_bytes
from factory_harness.faults import InjectedCrash
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.metrics.aggregate import aggregate_run_metrics
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import ModelRequest, ModelResponse, ScriptedAdapter
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.tools import (
    PROTECTED_MANIFEST_REL,
    ProtectedFileViolation,
    WorkspacePolicy,
    check_protected_files,
    load_workspace_policy,
)
from factory_harness.trace import TRACE_FIELDS
from service_factory.cli import main
from service_factory.gates import runner as gate_runner
from service_factory.gates.evidence import GateEvidence
from service_factory.gates.runner import _environment as gate_environment
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.pipeline import build as build_module
from service_factory.pipeline import resume as resume_module
from service_factory.pipeline.build import (
    _failure_signature,
    builder_messages,
    repair_messages,
    run_repair_turn,
)
from service_factory.pipeline.build_artifacts import VerificationReport
from service_factory.pipeline.configs import load_stage_configs
from service_factory.planner.models import Plan
from service_factory.render import render_workspace
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import NormalizedSpec

FIXTURES = {
    "pingpong": (
        PINGPONG_DIR,
        "default",
        "pingpong",
        "pingpong",
        ("pingpong", "/ping", "pingpong.pongs.v1", "publish_pong", "specs/pingpong"),
    ),
    "echo-chain": (
        ECHO_CHAIN_DIR,
        "echo-chain",
        "echo_chain",
        "echo-chain",
        ("echo-chain", "/echo", "echo-chain.requests.v1", "echo-chain.results.v1", "accept_echo"),
    ),
}


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def _write_config(tmp_path: Path, **overrides: Any) -> Path:
    lines = FACTORY_CONFIG_PATH.read_text(encoding="utf-8").splitlines()
    output: list[str] = []
    current_stage: str | None = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[limits.stages.") and stripped.endswith("]"):
            current_stage = stripped[len("[limits.stages.") : -1]
            output.append(line)
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            current_stage = None
            output.append(line)
            continue
        if "=" in stripped and not stripped.startswith("#"):
            key = stripped.split("=", 1)[0].strip()
            qualified = f"{current_stage}.{key}" if current_stage else key
            if qualified in overrides:
                line = f"{key} = {overrides[qualified]}"
        output.append(line)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "factory.toml"
    path.write_text("\n".join(output) + "\n", encoding="utf-8")
    return path


def _tamper_approval_version(run_dir: Path, run_id: str) -> None:
    artifact_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
    document = json.loads(artifact_path.read_text(encoding="utf-8"))
    document["payload"]["factory_version"] = "0.0.1"
    data = canonical_json(document).encode("utf-8")
    artifact_path.write_bytes(data)
    execute_sql(
        run_dir,
        "UPDATE approvals SET factory_version = ? WHERE run_id = ?",
        ("0.0.1", run_id),
    )
    execute_sql(
        run_dir,
        "UPDATE artifacts SET sha256 = ? WHERE run_id = ? AND stage = ? AND artifact_type = ?",
        (sha256_bytes(data), run_id, "human_gate", "approval_record"),
    )


def _approved_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    scenario: str = "default",
    spec_folder: Path = PINGPONG_DIR,
    config_path: Path | None = None,
) -> tuple[Path, str]:
    run_dir, run_id = start_paused_run(
        monkeypatch,
        tmp_path,
        capsys,
        spec_folder,
        scenario=scenario,
        config_path=config_path,
    )
    approve(run_id, capsys)
    return run_dir, run_id


def _assert_gate_artifact_hashes(run_dir: Path) -> set[str]:
    conn = connect(run_dir)
    try:
        gate_rows = rows(conn, "SELECT gate_id, artifacts_json FROM gate_evidence ORDER BY id")
    finally:
        conn.close()
    seen: set[str] = set()
    for item in gate_rows:
        for artifact in json.loads(item["artifacts_json"]):
            path = run_dir / artifact["path"]
            assert path.is_file(), (item["gate_id"], artifact["path"])
            assert sha256_bytes(path.read_bytes()) == artifact["sha256"], (
                item["gate_id"],
                artifact["path"],
            )
            seen.add(artifact["path"])
    return seen


def _bounded_metrics_document(
    metrics_doc: dict[str, Any], run_id: str, forbidden: tuple[str, ...]
) -> None:
    allowed_label_keys = {
        "stage",
        "outcome",
        "adapter",
        "direction",
        "kind",
        "limit",
        "status",
        "mode",
        "decision",
        "tool",
        "fault",
        "le",
    }
    for family_name, family in metrics_doc["harness_metrics"].items():
        for sample in family["samples"]:
            labels = sample["labels"]
            assert set(labels) <= allowed_label_keys, (family_name, labels)
            for value in labels.values():
                assert run_id not in value
                for term in forbidden:
                    assert term not in value.lower(), (family_name, labels, term)


@pytest.mark.parametrize(
    "tamper",
    [
        "missing_approval_artifact",
        "tampered_approval_artifact",
        "digest_mismatch",
        "incompatible_factory_version",
        "tampered_spec_artifact",
    ],
)
def test_resume_verifies_approval_before_builder_and_writes_nothing_on_mismatch(
    tamper: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path / tamper, capsys)
    artifact_approval = run_dir / "artifacts" / "human_gate" / "approval_record.json"
    artifact_spec = run_dir / "artifacts" / "spec_gate" / "normalized_spec.json"
    if tamper == "missing_approval_artifact":
        artifact_approval.unlink()
    elif tamper == "tampered_approval_artifact":
        artifact_approval.write_bytes(artifact_approval.read_bytes() + b" ")
    elif tamper == "digest_mismatch":
        execute_sql(
            run_dir,
            "UPDATE approvals SET spec_digest = ? WHERE run_id = ?",
            ("sha256:" + "0" * 64, run_id),
        )
    elif tamper == "incompatible_factory_version":
        _tamper_approval_version(run_dir, run_id)
    elif tamper == "tampered_spec_artifact":
        artifact_spec.write_bytes(artifact_spec.read_bytes() + b" ")

    snapshot = state_snapshot(run_dir)
    adapter_calls: list[str] = []

    def forbidden_adapter(config: Any) -> Any:
        adapter_calls.append(str(config.model_mode))
        raise AssertionError("adapter must not be constructed before approval verification")

    monkeypatch.setattr(resume_module, "make_model_adapter", forbidden_adapter)
    code, out, err = resume(run_id, capsys)

    assert code == 1
    assert "approval_digest_mismatch" in err
    assert adapter_calls == []
    assert not (run_dir / "workspace").exists()
    assert state_snapshot(run_dir) == snapshot


def test_resume_state_guard_rejects_invalid_state_or_missing_artifacts_without_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paused_dir, paused_id = start_paused_run(monkeypatch, tmp_path / "paused", capsys, PINGPONG_DIR)
    snapshot = state_snapshot(paused_dir)
    code, out, err = resume(paused_id, capsys)
    assert code == 1
    assert "resume_state_invalid" in err
    assert not (paused_dir / "workspace").exists()
    assert state_snapshot(paused_dir) == snapshot

    for case in (
        "missing_plan_row",
        "missing_approval_row",
        "missing_dod_file",
        "corrupt_plan_json",
        "plan_digest_mismatch",
        "unreadable_dod_file",
        "unknown_next_stage",
    ):
        case_root = tmp_path / case
        run_dir, run_id = _approved_run(monkeypatch, case_root, capsys)
        plan_path = run_dir / "artifacts" / "planner" / "plan.json"
        dod_path = run_dir / "artifacts" / "planner" / "dod_preview.json"
        if case == "missing_plan_row":
            execute_sql(
                run_dir,
                "DELETE FROM artifacts WHERE run_id = ? AND stage = ? AND artifact_type = ?",
                (run_id, "planner", "plan"),
            )
        elif case == "missing_approval_row":
            execute_sql(
                run_dir,
                "DELETE FROM artifacts WHERE run_id = ? AND stage = ? AND artifact_type = ?",
                (run_id, "human_gate", "approval_record"),
            )
        elif case == "missing_dod_file":
            dod_path.unlink()
        elif case == "corrupt_plan_json":
            plan_path.write_bytes(b"{")
            execute_sql(
                run_dir,
                "UPDATE artifacts SET sha256 = ? "
                "WHERE run_id = ? AND stage = ? AND artifact_type = ?",
                (sha256_bytes(b"{"), run_id, "planner", "plan"),
            )
        elif case == "plan_digest_mismatch":
            plan_path.write_bytes(plan_path.read_bytes() + b" ")
        elif case == "unknown_next_stage":
            execute_sql(
                run_dir,
                "UPDATE runs SET next_stage = ? WHERE run_id = ?",
                ("unexpected_stage", run_id),
            )
        snapshot = state_snapshot(run_dir)
        if case == "unreadable_dod_file":
            read_patch = monkeypatch.context()
            with read_patch as patch:
                read_bytes = Path.read_bytes

                def unreadable(
                    path: Path,
                    target: Path = dod_path,
                    original: Callable[[Path], bytes] = read_bytes,
                ) -> bytes:
                    if path == target:
                        raise PermissionError("unreadable DoD preview")
                    return original(path)

                patch.setattr(Path, "read_bytes", unreadable)
                code, out, err = resume(run_id, capsys)
        else:
            with nullcontext():
                code, out, err = resume(run_id, capsys)
        assert code != 0
        assert "error:" in err
        assert not (run_dir / "workspace").exists()
        assert state_snapshot(run_dir) == snapshot

    runs_dir = configure_scripted(monkeypatch, tmp_path / "cli")
    for bad_run_id in ("", "   ", "../escape", "does-not-exist"):
        code = main(["run", "--resume", bad_run_id])
        captured = capsys.readouterr()
        assert code != 0
        assert "error:" in captured.err
    code = main(["run", str(PINGPONG_DIR), "--resume", "some-id"])
    captured = capsys.readouterr()
    assert code == 2
    assert "error:" in captured.err
    assert not runs_dir.exists() or not any(path.is_dir() for path in runs_dir.iterdir())


def _builder_resume_snapshot(run_dir: Path) -> dict[str, Any]:
    conn = connect(run_dir)
    try:
        model_calls = rows(conn, "SELECT * FROM model_calls WHERE stage = 'builder' ORDER BY id")
        tool_calls = rows(conn, "SELECT * FROM tool_calls WHERE stage = 'builder' ORDER BY id")
        trace = rows(conn, "SELECT * FROM trace_events WHERE stage = 'builder' ORDER BY id")
        checkpoints = rows(conn, "SELECT * FROM checkpoints WHERE stage = 'builder' ORDER BY id")
    finally:
        conn.close()
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    builder_gate_results = [
        entry
        for entry in metrics_doc["gate_results"]
        if isinstance(entry, dict) and entry.get("stage") == "builder"
    ]
    builder_metrics = {
        family: [
            sample
            for sample in data["samples"]
            if (sample.get("labels") or {}).get("stage") == "builder"
        ]
        for family, data in metrics_doc["harness_metrics"].items()
    }
    builder_metrics = {family: samples for family, samples in builder_metrics.items() if samples}
    return {
        "model_calls": model_calls,
        "tool_calls": tool_calls,
        "trace": trace,
        "checkpoints": checkpoints,
        "gate_results": builder_gate_results,
        "metrics": builder_metrics,
    }


def _interrupt_at_verifier(
    monkeypatch: pytest.MonkeyPatch,
    run_id: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def crash_verifier(**_: Any) -> Any:
        raise InjectedCrash()

    with monkeypatch.context() as patch:
        patch.setattr(resume_module, "run_verifier_repair_stage", crash_verifier)
        with pytest.raises(InjectedCrash):
            resume(run_id, capsys)
    capsys.readouterr()


def test_resume_verifier_entry_skips_builder_and_continues(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys)

    _interrupt_at_verifier(monkeypatch, run_id, capsys)

    crashed = run_row(run_dir, run_id)
    assert crashed["status"] == "running"
    assert crashed["next_stage"] == "verifier_repair"
    before = _builder_resume_snapshot(run_dir)
    assert before["model_calls"]
    assert before["tool_calls"]
    trace_events = [item["event"] for item in before["trace"]]
    assert trace_events.count("stage_started") == 1
    assert trace_events[-3:] == ["gate_result", "gate_result", "transition"]
    assert trace_events.count("transition") == 1
    assert all(item["stage"] == "builder" for item in before["trace"])
    assert before["checkpoints"]
    assert before["gate_results"] == [{"stage": "builder", "status": "pass"}]

    builder_calls: list[bool] = []
    verifier_calls: list[bool] = []

    def forbidden_builder(**_: Any) -> Any:
        builder_calls.append(True)
        raise AssertionError("builder must not run when resuming verifier_repair")

    class Sentinel(BaseException):
        pass

    def stop_verifier(**_: Any) -> Any:
        verifier_calls.append(True)
        raise Sentinel()

    monkeypatch.setattr(resume_module, "run_builder_stage", forbidden_builder)
    monkeypatch.setattr(resume_module, "run_verifier_repair_stage", stop_verifier)
    with pytest.raises(Sentinel):
        resume(run_id, capsys)
    capsys.readouterr()

    assert verifier_calls == [True]
    assert builder_calls == []
    after = _builder_resume_snapshot(run_dir)
    assert after == before


@pytest.mark.parametrize("damage", ["legacy", "missing", "symlink", "read_error"])
def test_resume_rejects_workspace_without_current_factory_contract_test(
    damage: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys)
    _interrupt_at_verifier(monkeypatch, run_id, capsys)
    workspace = run_dir / "workspace" / "pingpong"
    relative_path = "tests/integration/test_contract.py"
    contract_path = workspace / relative_path
    if damage == "legacy":
        # The old oracle used the same public node name. Its manifests agree with its bytes.
        legacy = b"def test_http_kafka_event_contract_schema():\n    assert True\n"
        contract_path.write_bytes(legacy)
        for manifest_path, files_key in (
            (workspace / PROTECTED_MANIFEST_REL, "protected_files"),
            (workspace / ".factory/render_attribution.json", "files"),
        ):
            document = json.loads(manifest_path.read_bytes())
            for entry in document[files_key]:
                if entry["path"] == relative_path:
                    entry["sha256"] = sha256_bytes(legacy)
            manifest_path.write_text(json.dumps(document), encoding="utf-8")
        assert not check_protected_files(workspace, load_workspace_policy(workspace))
    elif damage == "missing":
        contract_path.unlink()
    elif damage == "symlink":
        target = contract_path.with_name("current_contract.py")
        contract_path.rename(target)
        contract_path.symlink_to(target.name)
    else:
        read_bytes = Path.read_bytes

        def unreadable(path: Path) -> bytes:
            if path == contract_path:
                raise PermissionError("unreadable contract test")
            return read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", unreadable)

    def forbidden_stage(**_: Any) -> Any:
        pytest.fail("resume ran a stage without the current factory contract test")

    monkeypatch.setattr(resume_module, "run_builder_stage", forbidden_stage)
    monkeypatch.setattr(resume_module, "run_verifier_repair_stage", forbidden_stage)
    snapshot = state_snapshot(run_dir)
    code, _, err = resume(run_id, capsys)
    assert code == 1
    assert "resume_state_invalid" in err and relative_path in err
    assert state_snapshot(run_dir) == snapshot


def test_resume_rejects_previous_render_contract_test_without_mutation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys)
    _interrupt_at_verifier(monkeypatch, run_id, capsys)
    workspace = run_dir / "workspace" / "pingpong"
    relative_path = "tests/integration/test_contract.py"
    contract_path = workspace / relative_path
    current = contract_path.read_bytes()
    # A workspace rendered by the previous contract oracle has different bytes
    # for the same public node. Update its manifests so only the current-render
    # guard can reject it, and verify that rejection does not mutate state.
    previous = current.replace(b"def _event_correlation(", b"def _previous_event_correlation(")
    assert previous != current
    contract_path.write_bytes(previous)
    for manifest_path, files_key in (
        (workspace / PROTECTED_MANIFEST_REL, "protected_files"),
        (workspace / ".factory/render_attribution.json", "files"),
    ):
        document = json.loads(manifest_path.read_bytes())
        for entry in document[files_key]:
            if entry["path"] == relative_path:
                entry["sha256"] = sha256_bytes(previous)
        manifest_path.write_text(json.dumps(document), encoding="utf-8")
    assert not check_protected_files(workspace, load_workspace_policy(workspace))

    def forbidden_stage(**_: Any) -> Any:
        pytest.fail("resume ran a stage for a previous-render workspace")

    monkeypatch.setattr(resume_module, "run_builder_stage", forbidden_stage)
    monkeypatch.setattr(resume_module, "run_verifier_repair_stage", forbidden_stage)
    snapshot = state_snapshot(run_dir)
    code, _, err = resume(run_id, capsys)
    assert code == 1
    assert "resume_state_invalid" in err and relative_path in err
    assert contract_path.read_bytes() == previous
    assert state_snapshot(run_dir) == snapshot


def test_resume_rejects_previous_render_runtime_test_without_mutation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys)
    _interrupt_at_verifier(monkeypatch, run_id, capsys)
    workspace = run_dir / "workspace" / "pingpong"
    relative_path = "tests/integration/test_runtime_surfaces.py"
    runtime_path = workspace / relative_path
    current = runtime_path.read_bytes()
    previous = current.replace(
        b"def test_http_metric_labels_are_bounded(",
        b"def _previous_http_metric_labels_are_bounded(",
    )
    assert previous != current
    runtime_path.write_bytes(previous)
    for manifest_path, files_key in (
        (workspace / PROTECTED_MANIFEST_REL, "protected_files"),
        (workspace / ".factory/render_attribution.json", "files"),
    ):
        document = json.loads(manifest_path.read_bytes())
        for entry in document[files_key]:
            if entry["path"] == relative_path:
                entry["sha256"] = sha256_bytes(previous)
        manifest_path.write_text(json.dumps(document), encoding="utf-8")
    assert not check_protected_files(workspace, load_workspace_policy(workspace))

    def forbidden_stage(**_: Any) -> Any:
        pytest.fail("resume ran a stage for a previous-render runtime test")

    monkeypatch.setattr(resume_module, "run_builder_stage", forbidden_stage)
    monkeypatch.setattr(resume_module, "run_verifier_repair_stage", forbidden_stage)
    snapshot = state_snapshot(run_dir)
    code, _, err = resume(run_id, capsys)
    assert code == 1
    assert "resume_state_invalid" in err and relative_path in err
    assert runtime_path.read_bytes() == previous
    assert state_snapshot(run_dir) == snapshot


def test_resume_verifier_charges_builder_against_run_iteration_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys, scenario="repair")
    _interrupt_at_verifier(monkeypatch, run_id, capsys)
    before = _builder_resume_snapshot(run_dir)
    assert len(before["model_calls"]) == 2
    monkeypatch.setenv("FACTORY_CONFIG", str(_write_config(tmp_path, max_iterations=2)))
    failure = GateEvidence(
        gate_id="G4",
        name="unit_tests",
        status="fail",
        started_at="2026-12-26T00:00:00Z",
        finished_at="2026-12-26T00:00:01Z",
        command="pytest tests/unit",
        exit_code=1,
    )
    monkeypatch.setattr(build_module, "run_verifier_gates", lambda **_: [failure])

    code, out, err = resume(run_id, capsys)

    assert code == 1, (out, err)
    assert "limit_exceeded: iterations" in err
    assert run_row(run_dir, run_id)["status"] == "limit_exceeded"
    with closing(connect(run_dir)) as conn:
        assert not rows(conn, "SELECT * FROM model_calls WHERE stage = 'verifier_repair'")
    assert _builder_resume_snapshot(run_dir) == before


@pytest.mark.parametrize("crash_point", ["before_metrics", "before_transition", "verifier"])
def test_resume_verifier_preserves_builder_metrics_after_process_exit(
    crash_point: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys)
    crash_script = """\
import os
import sys
from service_factory.cli import main
from service_factory.pipeline import resume

def exit_before_transition(self, run_id, **kwargs):
    if kwargs.get("next_stage") == "verifier_repair":
        os._exit(42)
    return update_run(self, run_id, **kwargs)

if sys.argv[2] == "before_metrics":
    resume.merge_metrics_files = lambda *args, **kwargs: os._exit(42)
elif sys.argv[2] == "before_transition":
    update_run = resume.RunStore.update_run
    resume.RunStore.update_run = exit_before_transition
else:
    resume.run_verifier_repair_stage = lambda **_: os._exit(42)

sys.exit(main(["run", "--resume", sys.argv[1]]))
"""
    crashed = subprocess.run(
        [sys.executable, "-c", crash_script, run_id, crash_point],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert crashed.returncode == 42, crashed.stderr
    assert run_row(run_dir, run_id)["next_stage"] == (
        "verifier_repair" if crash_point == "verifier" else "builder"
    )
    before = _builder_resume_snapshot(run_dir)
    assert before["gate_results"] == (
        [] if crash_point == "before_metrics" else [{"stage": "builder", "status": "pass"}]
    )

    # Supply passing verifier evidence without running build tools or Kafka.
    pytest_facts = {
        "tests": 1,
        "passed": 1,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "parse_ok": True,
        "junit": "junit.xml",
    }
    verifier_gates = [
        GateEvidence(
            gate_id=gate_id,
            name=name,
            status="pass",
            started_at="2026-12-26T00:00:00Z",
            finished_at="2026-12-26T00:00:01Z",
            exit_code=0,
            facts=facts,
        )
        for gate_id, name, facts in (
            ("G3", "static_quality", {"commands": [{"exit_code": 0, "timed_out": False}]}),
            ("G4", "unit_tests", pytest_facts),
            (
                "G5",
                "integration_tests",
                {**pytest_facts, "http_tests": 1, "kafka_tests": 1, "contract_schema_tests": 1},
            ),
        )
    ]
    monkeypatch.setattr(build_module, "run_verifier_gates", lambda **_: verifier_gates)
    monkeypatch.setattr(
        resume_module, "make_release_target", lambda **kwargs: StaticReleaseTarget(kwargs["spec"])
    )
    code, out, err = resume(run_id, capsys)
    assert code == 0, (out, err)
    assert run_row(run_dir, run_id)["status"] == "completed"
    after = _builder_resume_snapshot(run_dir)
    assert after["gate_results"] == [{"stage": "builder", "status": "pass"}]
    if crash_point != "before_metrics":
        assert after == before
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        metric_value(
            metrics_doc, "factory_harness_stage_runs_total", stage="builder", outcome="pass"
        )
        == 1.0
    )
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert (
        metric_value(
            {"harness_metrics": report["metrics"]["summary"]},
            "factory_harness_stage_runs_total",
            stage="builder",
            outcome="pass",
        )
        == 1.0
    )


@pytest.mark.parametrize("bad_policy", [None, b"{", b"{}"], ids=["missing", "json", "schema"])
def test_resume_verifier_invalid_workspace_policy_can_be_retried(
    bad_policy: bytes | None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys)
    _interrupt_at_verifier(monkeypatch, run_id, capsys)
    policy_path = run_dir / "workspace" / "pingpong" / PROTECTED_MANIFEST_REL
    original = policy_path.read_bytes()
    if bad_policy is None:
        policy_path.unlink()
    else:
        policy_path.write_bytes(bad_policy)
    snapshot = state_snapshot(run_dir)

    code, _, err = resume(run_id, capsys)

    assert code == 1
    assert "resume_state_invalid" in err
    assert state_snapshot(run_dir) == snapshot

    policy_path.write_bytes(original)
    before = _builder_resume_snapshot(run_dir)
    _interrupt_at_verifier(monkeypatch, run_id, capsys)
    assert run_row(run_dir, run_id)["next_stage"] == "verifier_repair"
    assert _builder_resume_snapshot(run_dir) == before


@pytest.mark.parametrize("damage", ["missing_file", "invalid_json", "digest_mismatch"])
def test_resume_verifier_rejects_invalid_committed_builder_manifest(
    damage: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys)
    _interrupt_at_verifier(monkeypatch, run_id, capsys)
    manifest_path = run_dir / "artifacts" / "builder" / "build_manifest.json"
    if damage == "missing_file":
        manifest_path.unlink()
    elif damage == "invalid_json":
        manifest_path.write_bytes(b"{")
        execute_sql(
            run_dir,
            "UPDATE artifacts SET sha256 = ? WHERE stage = 'builder' AND artifact_type = ?",
            (sha256_bytes(b"{"), "build_manifest"),
        )
    else:
        manifest_path.write_bytes(manifest_path.read_bytes() + b" ")
    snapshot = state_snapshot(run_dir)

    code, _, err = resume(run_id, capsys)

    assert code == 1
    assert "resume_state_invalid" in err
    assert "builder/build_manifest" in err
    assert state_snapshot(run_dir) == snapshot


def test_resume_verifier_state_requires_builder_evidence_and_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path / "no_evidence", capsys)
    execute_sql(
        run_dir,
        "UPDATE runs SET status = ?, next_stage = ? WHERE run_id = ?",
        ("running", "verifier_repair", run_id),
    )
    snapshot = state_snapshot(run_dir)
    code, out, err = resume(run_id, capsys)
    assert code == 1
    assert "resume_state_invalid" in err
    assert not (run_dir / "workspace").exists()
    assert state_snapshot(run_dir) == snapshot

    run_dir, run_id = _approved_run(monkeypatch, tmp_path / "missing_workspace", capsys)

    _interrupt_at_verifier(monkeypatch, run_id, capsys)
    assert run_row(run_dir, run_id)["next_stage"] == "verifier_repair"
    assert (run_dir / "artifacts" / "builder" / "build_manifest.json").is_file()
    assert (run_dir / "workspace" / "pingpong").is_dir()

    shutil.rmtree(run_dir / "workspace")
    snapshot = state_snapshot(run_dir)
    code, out, err = resume(run_id, capsys)
    assert code == 1
    assert "resume_state_invalid" in err
    assert not (run_dir / "workspace").exists()
    assert state_snapshot(run_dir) == snapshot


class _ScriptedSpyAdapter:
    def __init__(
        self,
        inner: ScriptedAdapter,
        stages: list[str],
        workspace: Path,
        observed: list[bool],
    ) -> None:
        self.inner = inner
        self.stages = stages
        self.workspace = workspace
        self.observed = observed

    def complete(self, request: ModelRequest) -> ModelResponse:
        stage = str(request.metadata.get("stage"))
        self.stages.append(stage)
        if stage == "builder" and not self.observed:
            self.observed.append(self.workspace.is_dir())
            assert self.observed[-1] is True
        return self.inner.complete(request)


@pytest.mark.docker
def test_scripted_resume_green_for_pingpong_and_echo_chain(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for spec_key, (spec_dir, scenario, package, service_name, forbidden) in FIXTURES.items():
        case_root = tmp_path / spec_key
        run_dir, run_id = _approved_run(
            monkeypatch, case_root, capsys, scenario=scenario, spec_folder=spec_dir
        )
        inner = ScriptedAdapter(REPO_ROOT / "fixtures" / "scripted")
        workspace_seen_at_first_call: list[bool] = []
        stages: list[str] = []
        spy = _ScriptedSpyAdapter(
            inner,
            stages,
            run_dir / "workspace" / service_name,
            workspace_seen_at_first_call,
        )
        monkeypatch.setattr(
            resume_module,
            "make_model_adapter",
            lambda _config, adapter=spy: (adapter, "scripted"),
        )
        code, out, err = resume(
            run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
        )
        assert code == 0, (spec_key, out, err)
        assert "status: completed" in out
        assert "report: report.json" in out
        assert "next_stage:" not in out
        assert stages[0] == "builder"
        assert "verifier_repair" not in stages
        assert workspace_seen_at_first_call == [True]

        workspace = run_dir / "workspace" / service_name
        assert workspace.is_dir()
        policy = load_workspace_policy(workspace)
        assert check_protected_files(workspace, policy) == []

        row = run_row(run_dir, run_id)
        assert row["status"] == "completed"
        assert row["next_stage"] is None
        assert row["error_code"] is None

        build_manifest = artifact_payload(run_dir, "builder", "build_manifest")
        assert build_manifest["protected_hashes_unchanged"] is True
        assert build_manifest["service_name"] == service_name
        assert {entry["path"] for entry in build_manifest["model_written_files"]} >= {
            f"src/{package}/domain/{'ping.py' if spec_key == 'pingpong' else 'echo.py'}",
        }
        for entry in build_manifest["model_written_files"]:
            target = workspace / entry["path"]
            assert target.is_file()
            assert entry["sha256"] == sha256_bytes(target.read_bytes())
        assert build_manifest["protected_files"] == [
            entry.model_dump(mode="json") for entry in policy.protected_files
        ]

        report = artifact_payload(run_dir, "verifier_repair", "verification_report")
        assert report["status"] == "pass"
        assert report["repair_attempts"] == 0
        assert report["protected_hashes_unchanged"] is True
        assert [gate["gate_id"] for gate in report["gates"]] == ["G3", "G4", "G5"]
        assert all(gate["status"] == "pass" for gate in report["gates"])
        for gate in report["gates"]:
            assert gate["artifacts"]
            for artifact in gate["artifacts"]:
                path = run_dir / artifact["path"]
                assert path.is_file()
                assert sha256_bytes(path.read_bytes()) == artifact["sha256"]

        conn = connect(run_dir)
        try:
            artifacts = rows(conn, "SELECT stage, artifact_type FROM artifacts ORDER BY id")
            assert ("builder", "build_manifest") in [
                (item["stage"], item["artifact_type"]) for item in artifacts
            ]
            assert ("verifier_repair", "verification_report") in [
                (item["stage"], item["artifact_type"]) for item in artifacts
            ]
            checkpoints = rows(
                conn, "SELECT stage, step, model_call_index FROM checkpoints ORDER BY id"
            )
            assert any(item["stage"] == "builder" for item in checkpoints)
            assert any(item["stage"] == "verifier_repair" for item in checkpoints)
            calls = rows(conn, "SELECT stage, adapter, status FROM model_calls ORDER BY id")
            assert [item["stage"] for item in calls if item["stage"] == "verifier_repair"] == []
            assert sum(1 for item in calls if item["stage"] == "builder") == 2
            assert all(item["adapter"] == "scripted" for item in calls)
            tool_rows = rows(conn, "SELECT stage, tool_name, status FROM tool_calls ORDER BY id")
            assert tool_rows
            assert all(item["status"] == "committed" for item in tool_rows)
            assert {item["tool_name"] for item in tool_rows} <= {
                "list_files",
                "read_file",
                "write_file",
                "finish_stage",
            }
            assert {item["stage"] for item in tool_rows} == {"builder"}
            gate_rows = rows(
                conn,
                "SELECT gate_id, name, status, facts_json, artifacts_json "
                "FROM gate_evidence ORDER BY id",
            )
            gate_status = {item["gate_id"]: item["status"] for item in gate_rows}
            assert gate_status == {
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
            assert len(gate_rows) == 9
            for item in gate_rows:
                facts = json.loads(item["facts_json"])
                if item["gate_id"] == "G1":
                    assert facts["verdict_status"] == "pass"
                    assert facts["error_count"] == 0
                    assert facts["matches_spec_digest"] is True
                elif item["gate_id"] == "G2":
                    assert facts["plan_valid"] is True
                    assert facts["dod_preview_valid"] is True
                    assert facts["coverage_valid"] is True
                    assert facts["digests_match"] is True
                    assert facts["approval_decision"] == "yes"
                elif item["gate_id"] == "G3":
                    assert all(command["exit_code"] == 0 for command in facts["commands"])
                elif item["gate_id"] in {"G4", "G5"}:
                    assert facts["passed"] > 0
                    assert facts["failed"] == 0
                    assert facts["errors"] == 0
                    assert facts["skipped"] == 0
                    assert facts["parse_ok"] is True
                    assert facts["junit"].endswith(".xml")
                    if item["gate_id"] == "G5":
                        assert facts["contract_schema_tests"] >= 1
                        assert facts["http_tests"] >= 1
                        assert facts["kafka_tests"] >= 1
                elif item["gate_id"] == "G6":
                    assert facts["build_ok"] is True
                    assert facts["image_digest"].startswith("sha256:")
                elif item["gate_id"] == "G7":
                    assert facts["target_kind"] == "local"
                    assert facts["healthy"] is True
                elif item["gate_id"] == "G8":
                    assert facts["all_passed"] is True
                    assert facts["run_marker"]
                    assert facts["passed_checks"] == len(facts["checks"])
                elif item["gate_id"] == "G9":
                    assert facts["required_series_present"] is True
                    assert facts["dashboard_valid"] is True
                    assert facts["dashboard_missing_series"] == []
            trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
            trace_rows = [json.loads(line) for line in trace_text.splitlines() if line.strip()]
            assert trace_rows
            for item in trace_rows:
                assert tuple(item) == TRACE_FIELDS
            events = {(item["stage"], item["event"]) for item in trace_rows}
            assert ("builder", "tool_call") in events
            assert ("release_verify", "stage_started") in events
            assert ("release_verify", "transition") in events
            assert ("dod_report", "stage_started") in events
            assert ("dod_report", "transition") in events
            assert ("builder", "tool_result") in events
            assert ("builder", "model_request") in events
            assert ("builder", "model_response") in events
            assert ("builder", "transition") in events
            assert ("verifier_repair", "gate_result") in events
            assert ("verifier_repair", "transition") in events
        finally:
            conn.close()

        seen_artifacts = _assert_gate_artifact_hashes(run_dir)
        for gate_id in ("G1", "G2", "G3", "G6", "G7", "G8", "G9"):
            assert (run_dir / "evidence" / "attempt-0" / f"{gate_id}.json").is_file()
        assert "evidence/attempt-0/G4-unit_tests.xml" in seen_artifacts
        assert "evidence/attempt-0/G5-integration_tests.xml" in seen_artifacts
        report_doc = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        assert report_doc["overall"] == "pass"
        assert report_doc["manual_edits"] == {"count": 0, "entries": []}
        assert [gate["gate_id"] for gate in report_doc["gates"]] == [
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
        assert all(gate["status"] == "pass" for gate in report_doc["gates"])
        assert report_doc["target"] == {"kind": "local", "namespace": None}
        assert report_doc["spec"]["name"] == service_name
        assert report_doc["metrics"]["summary"]
        assert report_doc["metrics"]["metrics_json"] == "metrics.json"
        assert report_doc["metrics"]["metrics_prom"] == "metrics.prom"
        assert report_doc["manual_edits"]["count"] == 0
        g8 = next(gate for gate in report_doc["gates"] if gate["gate_id"] == "G8")
        assert g8["facts"]["all_passed"] is True
        if spec_key == "echo-chain":
            kafka_check = next(
                item for item in g8["facts"]["checks"] if item["check_type"] == "kafka_event"
            )
            assert kafka_check["facts"]["matched"]["data.length"] == 10
            assert kafka_check["facts"]["matched"]["data.text"] == "hello echo"
        service_log = (run_dir / "evidence" / "attempt-0" / "service.log").read_text(
            encoding="utf-8"
        )
        assert "kafka:19092" not in service_log
        assert "127.0.0.1" not in service_log
        report_md = (run_dir / "report.md").read_text(encoding="utf-8")
        assert "overall: **pass**" in report_md
        assert "[metrics.json](metrics.json)" in report_md
        assert "[metrics.prom](metrics.prom)" in report_md
        assert "0 manual edits" in report_md
        assert (run_dir / "artifacts" / "release_verify" / "release_evidence.json").is_file()
        metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
        assert metrics_doc["status"] == "completed"
        assert metrics_doc["manual_edits"] == 0
        assert metrics_doc["harness_metrics"]["factory_harness_runs_total"]["samples"] == [
            {
                "name": "factory_harness_runs_total",
                "labels": {"mode": "scripted", "outcome": "completed"},
                "value": 1.0,
            }
        ]
        assert any(
            sample["name"] == "factory_harness_run_duration_seconds_count"
            and sample["labels"] == {"mode": "scripted"}
            and sample["value"] == 1.0
            for sample in metrics_doc["harness_metrics"]["factory_harness_run_duration_seconds"][
                "samples"
            ]
        )
        for stage_name in ("release_verify", "dod_report"):
            assert (
                metric_value(
                    metrics_doc,
                    "factory_harness_stage_runs_total",
                    stage=stage_name,
                    outcome="pass",
                )
                == 1.0
            )
            assert (
                metric_value(
                    metrics_doc,
                    "factory_harness_checkpoints_total",
                    stage=stage_name,
                )
                >= 1.0
            )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_stage_runs_total",
                stage="builder",
                outcome="pass",
            )
            == 1.0
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_stage_runs_total",
                stage="verifier_repair",
                outcome="pass",
            )
            == 1.0
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_model_calls_total",
                stage="builder",
                adapter="scripted",
                outcome="success",
            )
            == 2.0
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_model_calls_total",
                stage="verifier_repair",
                adapter="scripted",
                outcome="success",
            )
            == 0.0
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_context_tokens",
                stage="builder",
                kind="available",
            )
            == 80_000.0
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_context_tokens",
                stage="builder",
                kind="selected",
            )
            > 0
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_repair_attempts_total",
                stage="verifier_repair",
            )
            == 0.0
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_tool_calls_total",
                stage="builder",
                tool="write_file",
                outcome="success",
            )
            >= 5
        )
        assert metrics_doc["harness_metrics"]["factory_harness_tool_call_duration_seconds"][
            "samples"
        ]
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_checkpoints_total",
                stage="builder",
            )
            >= 1
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_checkpoints_total",
                stage="verifier_repair",
            )
            >= 1
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_limit_hits_total",
                limit="tokens",
            )
            == 0.0
        )
        prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
        bounded_prom_check(prom_text, run_id, forbidden)
        _bounded_metrics_document(metrics_doc, run_id, forbidden)


@pytest.mark.docker
def test_repair_loop_uses_failing_evidence_and_cited_files_and_fixes_gates(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys, scenario="repair")
    inner = ScriptedAdapter(REPO_ROOT / "fixtures" / "scripted")
    requests: list[ModelRequest] = []

    class _SpyAdapter:
        def complete(self, request: ModelRequest) -> ModelResponse:
            requests.append(request)
            return inner.complete(request)

    spy = _SpyAdapter()
    monkeypatch.setattr(resume_module, "make_model_adapter", lambda _config: (spy, "scripted"))
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
    )
    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 0, (out, err)

    repair_requests = [
        request for request in requests if request.metadata.get("stage") == "verifier_repair"
    ]
    assert len(repair_requests) == 2
    system_text = repair_requests[0].messages[0].content
    user_text = repair_requests[0].messages[1].content
    assert "Repair stage" in system_text
    assert "<failing_gate_evidence>" in user_text
    assert "<cited_files>" in user_text
    assert "output_excerpt" in user_text
    assert "PublishPongHandler" in user_text
    assert "rejected" in user_text
    assert "<plan>" not in user_text
    assert "<normalized_spec>" not in user_text
    for request in repair_requests:
        assert request.tool_schemas is not None
        assert {schema["function"]["name"] for schema in request.tool_schemas} == {
            "list_files",
            "read_file",
            "write_file",
            "finish_stage",
        }

    report = artifact_payload(run_dir, "verifier_repair", "verification_report")
    assert report["status"] == "pass"
    assert report["repair_attempts"] == 1
    assert all(gate["status"] == "pass" for gate in report["gates"])
    repair_artifacts = _assert_gate_artifact_hashes(run_dir)
    for attempt in (0, 1):
        assert (run_dir / "evidence" / f"attempt-{attempt}" / "G3.json").is_file()
        assert f"evidence/attempt-{attempt}/G3-static_quality.log" in repair_artifacts
        assert f"evidence/attempt-{attempt}/G4-unit_tests.xml" in repair_artifacts
        assert f"evidence/attempt-{attempt}/G5-integration_tests.xml" in repair_artifacts

    conn = connect(run_dir)
    try:
        gate_rows = rows(
            conn,
            "SELECT gate_id, status FROM gate_evidence "
            "WHERE gate_id IN ('G3','G4','G5') ORDER BY id",
        )
        assert [(item["gate_id"], item["status"]) for item in gate_rows] == [
            ("G3", "fail"),
            ("G4", "fail"),
            ("G5", "fail"),
            ("G3", "pass"),
            ("G4", "pass"),
            ("G5", "pass"),
        ]
        repair_tools = rows(
            conn,
            "SELECT tool_name, status FROM tool_calls WHERE stage = ? ORDER BY id",
            ("verifier_repair",),
        )
        assert [item["tool_name"] for item in repair_tools] == ["write_file", "finish_stage"]
        assert all(item["status"] == "committed" for item in repair_tools)
        repair_calls = rows(
            conn,
            "SELECT model_call_index, status FROM model_calls WHERE stage = ? ORDER BY id",
            ("verifier_repair",),
        )
        assert [item["model_call_index"] for item in repair_calls] == [1, 2]
    finally:
        conn.close()
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_repair_attempts_total",
            stage="verifier_repair",
        )
        == 1.0
    )
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_tool_calls_total",
            stage="verifier_repair",
            tool="write_file",
            outcome="success",
        )
        == 1.0
    )


def test_repair_messages_exclude_passing_gate_evidence_and_include_only_cited_files(
    tmp_path: Path,
) -> None:
    golden = load_template_manifest()
    validated = run_deterministic_validation(PINGPONG_DIR, golden)
    assert validated.spec is not None
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    structured = json.loads(
        (REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json").read_text(
            encoding="utf-8"
        )
    )["structured"]
    plan = Plan.model_validate(structured["plan"])
    rendered = render_workspace(
        spec=spec,
        plan=plan,
        manifest=golden,
        run_dir=tmp_path,
        redactor=Redactor(),
    )
    cited = rendered.workspace_root / "src" / "pingpong" / "application" / "use_cases" / "cited.py"
    cited.write_text("CITED_MARKER = True\n", encoding="utf-8")
    gates = [
        GateEvidence(
            gate_id="G3",
            name="static_quality",
            status="pass",
            started_at="2026-12-26T00:00:00Z",
            finished_at="2026-12-26T00:00:01Z",
            command="PASSING_STATIC_COMMAND",
            exit_code=0,
            facts={"output_excerpt": "PASSING_STATIC_EVIDENCE"},
        ),
        GateEvidence(
            gate_id="G4",
            name="unit_tests",
            status="fail",
            started_at="2026-12-26T00:00:02Z",
            finished_at="2026-12-26T00:00:03Z",
            command="FAILING_UNIT_COMMAND",
            exit_code=1,
            facts={
                "output_excerpt": "FAILING_UNIT_EVIDENCE",
                "cited_files": ["src/pingpong/application/use_cases/cited.py"],
            },
        ),
        GateEvidence(
            gate_id="G5",
            name="integration_tests",
            status="pass",
            started_at="2026-12-26T00:00:04Z",
            finished_at="2026-12-26T00:00:05Z",
            command="PASSING_INTEGRATION_COMMAND",
            exit_code=0,
            facts={"output_excerpt": "PASSING_INTEGRATION_EVIDENCE"},
        ),
    ]
    configs = load_stage_configs()
    messages = repair_messages(
        failing_gates=[gates[1]],
        workspace=rendered.workspace_root,
        stage_config=configs["verifier_repair"],
        redactor=Redactor(),
    )
    combined = messages[0].content + "\n" + messages[1].content
    assert "FAILING_UNIT_COMMAND" in combined
    assert "FAILING_UNIT_EVIDENCE" in combined
    assert "src/pingpong/application/use_cases/cited.py" in combined
    assert "CITED_MARKER = True" in combined
    for passing in (
        "PASSING_STATIC_COMMAND",
        "PASSING_STATIC_EVIDENCE",
        "PASSING_INTEGRATION_COMMAND",
        "PASSING_INTEGRATION_EVIDENCE",
        "G5",
    ):
        assert passing not in combined
    assert "<plan>" not in combined
    assert "<normalized_spec>" not in combined
    assert "<file_manifest>" not in combined

    builder = builder_messages(
        spec=spec,
        plan=plan,
        workspace=rendered.workspace_root,
        policy=load_workspace_policy(rendered.workspace_root),
        stage_config=configs["builder"],
        redactor=Redactor(),
    )
    builder_text = builder[1].content
    assert "<plan>" in builder_text
    assert "<normalized_spec>" in builder_text
    assert "<file_manifest>" in builder_text
    assert "Dockerfile" in builder_text
    assert "src/pingpong/domain/**" in builder_text


def test_repair_messages_normalize_volatile_gate_output_for_stable_resume_digests(
    tmp_path: Path,
) -> None:
    configs = load_stage_configs()
    stage_config = configs["verifier_repair"]

    def build_messages(output_excerpt: str, *, diagnostics: str | None = None) -> str:
        facts = {"output_excerpt": output_excerpt}
        if diagnostics is not None:
            facts["diagnostics"] = diagnostics
        gate = GateEvidence(
            gate_id="G5",
            name="integration_tests",
            status="fail",
            started_at="2026-12-26T00:00:00Z",
            finished_at="2026-12-26T00:00:05Z",
            command="python -m pytest tests/integration -q",
            exit_code=1,
            facts=facts,
        )
        messages = repair_messages(
            failing_gates=[gate],
            workspace=tmp_path,
            stage_config=stage_config,
            redactor=Redactor(),
        )
        return messages[1].content

    first = build_messages(
        "\n".join(
            [
                (
                    "%6|1798275783.090|FAIL|rdkafka#producer-1| "
                    "[thrd:127.0.0.1:58779/bootstrap]: Disconnected "
                    "(after 0ms in state APIVERSION_QUERY)"
                ),
                "bootstrap]: Disconnected: connection reset by peer (after 826ms in state UP)",
                "127.0.0.1:58779/1: Disconnected (after 12ms in state CONNECT)",
                (
                    '{"path": "/ping", "event": "unhandled_error", '
                    '"timestamp": "2026-12-26T09:03:05.317408Z"}'
                ),
                "FAILED tests/integration/test_contract.py::test_http_kafka_event_contract_schema",
                "1 failed, 1 warning in 6.91s",
            ]
        ),
        diagnostics="runtime diagnostic at localhost:58779",
    )
    second = build_messages(
        "\n".join(
            [
                (
                    "%6|1798276999.123|FAIL|rdkafka#producer-2| "
                    "[thrd:127.0.0.1:60111/bootstrap]: Disconnected "
                    "(after 4ms in state APIVERSION_QUERY)"
                ),
                "bootstrap]: Disconnected: connection closed by peer (after 3ms in state UP)",
                "127.0.0.1:60111/1: Disconnected (after 999ms in state CONNECT)",
                (
                    '{"path": "/ping", "event": "unhandled_error", '
                    '"timestamp": "2026-12-26T10:11:22.123456Z"}'
                ),
                "FAILED tests/integration/test_contract.py::test_http_kafka_event_contract_schema",
                "1 failed, 1 warning in 4.02s",
            ]
        ),
        diagnostics="runtime diagnostic at localhost:60111",
    )
    assert first == second
    assert "test_http_kafka_event_contract_schema" in first
    assert "<timestamp>" in first
    assert "<duration>" in first
    assert "rdkafka#" not in first
    assert "58779" not in first
    assert "60111" not in first
    assert "diagnostics" not in first

    # These literals were not normalized in the prompt before repeat detection.
    legacy_excerpt = "localhost:58779 attempt-7 2026-12-26T10:11:22+01:00"
    assert legacy_excerpt in build_messages(legacy_excerpt, diagnostics="signature only")
    assert build_messages(legacy_excerpt) == build_messages(
        legacy_excerpt, diagnostics="signature only"
    )


def test_verifier_failure_signature() -> None:
    names = {
        "G3": "static_quality",
        "G4": "unit_tests",
        "G5": "integration_tests",
    }

    def gate(
        gate_id: str,
        status: Literal["pass", "fail"] = "fail",
        *,
        facts: dict[str, Any] | None = None,
    ) -> GateEvidence:
        return GateEvidence(
            gate_id=gate_id,
            name=names[gate_id],
            status=status,
            started_at="2026-12-26T00:00:00Z",
            finished_at="2026-12-26T00:00:01Z",
            command=f"{gate_id} command",
            exit_code=0 if status == "pass" else 1,
            facts=facts or {},
        )

    def static_facts(lines: list[str], *, timed_out: bool = False) -> dict[str, Any]:
        return {
            "commands": [
                {
                    "command": "python -m ruff check --no-cache .",
                    "exit_code": 1,
                    "timed_out": timed_out,
                }
            ],
            "output_excerpt": "\n".join(lines),
        }

    def pytest_facts(lines: list[str], **overrides: Any) -> dict[str, Any]:
        facts: dict[str, Any] = {
            "tests": 2,
            "passed": 1,
            "failed": 1,
            "errors": 0,
            "skipped": 0,
            "parse_ok": True,
            "timed_out": False,
            "output_excerpt": "\n".join(lines),
        }
        facts.update(overrides)
        return facts

    static_first = gate(
        "G3",
        facts=static_facts(
            [
                "$ python -m ruff check --no-cache .",
                "src/pingpong/domain/ping.py:1:1: F401 'os' imported but unused",
                (
                    "src/pingpong/application/use_cases/publish_pong/handler.py:2:1: "
                    "F401 'sys' imported but unused"
                ),
                "Found 2 errors.",
            ]
        ),
    )
    static_second = gate(
        "G3",
        facts=static_facts(
            [
                "$ python -m ruff check --no-cache .",
                (
                    "src/pingpong/application/use_cases/publish_pong/handler.py:2:1: "
                    "F401 'sys' imported but unused"
                ),
                "src/pingpong/domain/ping.py:1:1: F401 'os' imported but unused",
                "Found 2 errors.",
            ]
        ),
    )
    unit_first = gate(
        "G4",
        facts=pytest_facts(
            [
                (
                    "%6|1798275783.090|FAIL|rdkafka#producer-1| "
                    "[thrd:127.0.0.1:58779/bootstrap]: volatile"
                ),
                (
                    "FAILED tests/unit/test_handler.py::test_status - "
                    "AssertionError: assert 'evidence/attempt-0/out.json' == 'accepted'"
                ),
                "1 failed in 1.20s at 2026-12-26T09:03:05.317408Z",
            ]
        ),
    )
    unit_second = gate(
        "G4",
        facts=pytest_facts(
            [
                "at 2026-12-26T10:11:22.123456Z",
                (
                    "FAILED tests/unit/test_handler.py::test_status - "
                    "AssertionError: assert 'evidence/attempt-1/out.json' == 'accepted'"
                ),
                (
                    "%6|1798276999.123|FAIL|rdkafka#producer-2| "
                    "[thrd:127.0.0.1:60111/bootstrap]: volatile"
                ),
                "1 failed in 4.02s",
            ]
        ),
    )
    assert _failure_signature([static_first, unit_first]) == _failure_signature(
        [unit_second, static_second]
    )

    changed_assertion = gate(
        "G4",
        facts=pytest_facts(
            [
                (
                    "FAILED tests/unit/test_handler.py::test_status - "
                    "AssertionError: assert 'pending' == 'accepted'"
                ),
                "1 failed in 1.20s",
            ]
        ),
    )
    assert _failure_signature([unit_first]) != _failure_signature([changed_assertion])
    assert _failure_signature([unit_first]) != _failure_signature([static_first, unit_first])

    assert (
        _failure_signature(
            [
                gate("G3", "pass"),
                gate("G4", "pass"),
                gate("G5", "pass"),
            ]
        )
        is None
    )
    timeout_gate = gate(
        "G4",
        facts=pytest_facts(
            [
                (
                    "FAILED tests/unit/test_handler.py::test_status - "
                    "AssertionError: assert 'rejected' == 'accepted'"
                )
            ],
            timed_out=True,
        ),
    )
    assert _failure_signature([timeout_gate]) is None
    timed_out_static = gate(
        "G3",
        facts=static_facts(
            ["src/pingpong/domain/ping.py:1:1: F401 'os' imported but unused"],
            timed_out=True,
        ),
    )
    assert _failure_signature([timed_out_static]) is None
    collection_error = gate(
        "G4",
        facts=pytest_facts(
            [
                "ERROR collecting tests/unit/test_handler.py",
                "ImportError while importing test module 'tests/unit/test_handler.py'",
            ],
            tests=0,
            passed=0,
            failed=0,
            errors=1,
        ),
    )
    assert _failure_signature([collection_error]) is None
    unparsed_junit = gate(
        "G4",
        facts=pytest_facts(
            [
                (
                    "FAILED tests/unit/test_handler.py::test_status - "
                    "AssertionError: assert 'rejected' == 'accepted'"
                )
            ],
            parse_ok=False,
        ),
    )
    assert _failure_signature([unparsed_junit]) is None
    assert _failure_signature([gate("G4", facts={"output_excerpt": "failed"})]) is None
    assert _failure_signature([gate("G4", facts={})]) is None
    assert (
        _failure_signature(
            [
                gate(
                    "G3",
                    facts=static_facts(["No module named ruff"], timed_out=False),
                )
            ]
        )
        is None
    )

    legacy_payload = {
        "schema_version": "1",
        "service_name": "pingpong",
        "spec_digest": "sha256:" + "a" * 64,
        "status": "fail",
        "gates": [unit_first.model_dump(mode="json")],
        "repair_attempts": 1,
        "protected_hashes_unchanged": True,
    }
    legacy_report = VerificationReport.model_validate(legacy_payload)
    assert legacy_report.stop_reason is None


def test_verifier_failure_signature_rejects_truncated_static_diagnostics() -> None:
    truncated_diagnostics = "\n".join(
        [
            "src/pingpong/domain/ping.py:1:1: F401 'os' imported but unused",
            "src/pingpong/domain/ping.py:2:1: F401 'sys' imported but unused",
            "[truncated]",
        ]
    )
    facts: dict[str, Any] = {
        "commands": [
            {
                "command": "python -m ruff check --no-cache .",
                "exit_code": 1,
                "timed_out": False,
            }
        ],
        "diagnostics": truncated_diagnostics,
        "output_excerpt": truncated_diagnostics,
    }
    gate = GateEvidence(
        gate_id="G3",
        name="static_quality",
        status="fail",
        started_at="2026-12-26T00:00:00Z",
        finished_at="2026-12-26T00:00:01Z",
        command="python -m ruff check --no-cache .",
        exit_code=1,
        facts=facts,
    )
    assert _failure_signature([gate]) is None
    legacy_gate = GateEvidence(
        gate_id="G3",
        name="static_quality",
        status="fail",
        started_at="2026-12-26T00:00:00Z",
        finished_at="2026-12-26T00:00:01Z",
        command="python -m ruff check --no-cache .",
        exit_code=1,
        facts={"output_excerpt": truncated_diagnostics},
    )
    assert _failure_signature([legacy_gate]) is None


def test_verifier_failure_signature_does_not_match_substring_test_names() -> None:
    def gate_for(lines: list[str]) -> GateEvidence:
        return GateEvidence(
            gate_id="G4",
            name="unit_tests",
            status="fail",
            started_at="2026-12-26T00:00:00Z",
            finished_at="2026-12-26T00:00:01Z",
            command="python -m pytest tests/unit -q",
            exit_code=1,
            facts={
                "tests": 2,
                "passed": 1,
                "failed": 1,
                "errors": 0,
                "skipped": 0,
                "parse_ok": True,
                "timed_out": False,
                "output_excerpt": "\n".join(lines),
            },
        )

    collision_only = gate_for(
        [
            "___________________________ test_status_code ___________________________",
            "E       assert 200 == 201",
            "FAILED tests/unit/test_handler.py::test_status",
        ]
    )
    assert _failure_signature([collision_only]) is None

    first = gate_for(
        [
            "___________________________ test_status_code ___________________________",
            "E       assert 200 == 201",
            "___________________________ test_status ___________________________",
            "E       assert 'rejected' == 'accepted'",
            "FAILED tests/unit/test_handler.py::test_status",
        ]
    )
    second = gate_for(
        [
            "___________________________ test_status_code ___________________________",
            "E       assert 200 == 201",
            "___________________________ test_status ___________________________",
            "E       assert 'pending' == 'accepted'",
            "FAILED tests/unit/test_handler.py::test_status",
        ]
    )
    first_signature = _failure_signature([first])
    assert first_signature is not None
    assert first_signature != _failure_signature([second])

    class_qualified = gate_for(
        [
            "______________________ TestHandler.test_status ______________________",
            "E       assert 'rejected' == 'accepted'",
            "FAILED tests/unit/test_handler.py::TestHandler::test_status",
        ]
    )
    assert _failure_signature([class_qualified]) is not None


def test_verifier_failure_signature_uses_real_ruff_and_ty_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    source_file = workspace / "src" / "mod.py"
    source_file.parent.mkdir(parents=True)
    (workspace / "tests").mkdir()
    (workspace / "src" / "typed_values.py").write_text('value: int = "wrong type"\n')

    def check(source: str, attempt: int) -> GateEvidence:
        source_file.write_text(source)
        return gate_runner._gate_static_quality(
            workspace=workspace,
            run_dir=tmp_path,
            limits=LimitTracker(RunLimits()),
            redactor=Redactor(),
            attempt=attempt,
        )

    first = _failure_signature([check("import os\n\nvalue=1\n", 0)])
    changed_lint = _failure_signature([check("import sys\n\nvalue=1\n", 1)])
    ty_only = _failure_signature([check("value = 1\n", 2)])
    syntax_error = _failure_signature([check("value = (\n", 3)])
    assert first is not None and changed_lint is not None and ty_only is not None
    assert "unformatted:" in first[0][1]
    assert "F401" in first[0][1] and "F401" in changed_lint[0][1]
    assert first != changed_lint
    assert first != ty_only
    assert "invalid-assignment" in ty_only[0][1]
    assert syntax_error is not None and "invalid-syntax:" in syntax_error[0][1]

    run_command = gate_runner._run_command

    def unrecognized_lint(*args: Any, **kwargs: Any) -> gate_runner.CommandResult:
        result = run_command(*args, **kwargs)
        if result.display.startswith("python -m ruff check"):
            return replace(result, output="")
        return result

    monkeypatch.setattr(gate_runner, "_run_command", unrecognized_lint)
    assert _failure_signature([check("import os\n\nvalue=1\n", 4)]) is None


@pytest.fixture
def real_pytest_gate(tmp_path: Path) -> Callable[..., GateEvidence]:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def run(source: str, *, attempt: int = 0, redactor: Redactor | None = None) -> GateEvidence:
        (workspace / "test_sample.py").write_text(source)
        return gate_runner._gate_pytest(
            gate_id="G4",
            name="unit_tests",
            target="test_sample.py",
            require_contract=False,
            workspace=workspace,
            run_dir=tmp_path,
            limits=LimitTracker(RunLimits()),
            redactor=redactor or Redactor(),
            attempt=attempt,
        )

    return run


@pytest.mark.parametrize(
    ("first_body", "second_body"),
    [
        ("assert '10ms' == '30ms'", "assert '20ms' == '30ms'"),
        ("assert '127.0.0.1:1234' == 'expected'", "assert '127.0.0.1:4567' == 'expected'"),
        (
            r'pytest.fail("same header\nerror actual: one", pytrace=False)',
            r'pytest.fail("same header\nerror actual: two", pytrace=False)',
        ),
    ],
    ids=["duration-operands", "port-operands", "multiline-junit"],
)
def test_verifier_failure_signature_preserves_real_pytest_details(
    real_pytest_gate: Callable[..., GateEvidence], first_body: str, second_body: str
) -> None:
    first = real_pytest_gate(f"import pytest\n\ndef test_sample():\n    {first_body}\n")
    second = real_pytest_gate(
        f"import pytest\n\ndef test_sample():\n    {second_body}\n", attempt=1
    )
    assert first.facts["diagnostics"] and second.facts["diagnostics"]
    first_signature = _failure_signature([first])
    second_signature = _failure_signature([second])
    assert first_signature is not None and second_signature is not None
    assert first_signature != second_signature


def test_verifier_failure_signature_rejects_redacted_assertion_operand(
    real_pytest_gate: Callable[..., GateEvidence],
) -> None:
    gate = real_pytest_gate(
        "def test_sample():\n    assert 'hidden-value' == 'expected'\n",
        redactor=Redactor(["hidden-value"]),
    )
    assert "hidden-value" not in str(gate.facts["diagnostics"])
    assert _failure_signature([gate]) is None


def test_verifier_failure_signature_ignores_generated_endpoint_logs(
    real_pytest_gate: Callable[..., GateEvidence],
) -> None:
    def check(endpoint: str, attempt: int) -> GateEvidence:
        return real_pytest_gate(
            f"def test_sample():\n    print('Kafka broker running at {endpoint}')\n"
            "    assert 10 == 20\n",
            attempt=attempt,
        )

    first = check("127.0.0.1:34567", 0)
    first_signature = _failure_signature([first])
    assert first_signature is not None
    for attempt, endpoint in enumerate(("[::1]:45678", "host.docker.internal:56789"), 1):
        assert _failure_signature([check(endpoint, attempt)]) == first_signature


def test_verifier_failure_signature_rejects_pytest_infrastructure_failures(
    real_pytest_gate: Callable[..., GateEvidence], tmp_path: Path
) -> None:
    test_failure = "def test_sample():\n    assert 10 == 20\n"
    assertion = real_pytest_gate(test_failure)
    assert _failure_signature([assertion]) is not None
    for exit_code in (0, 2, 3, 4, 5):
        assert _failure_signature([assertion.model_copy(update={"exit_code": exit_code})]) is None

    connection = real_pytest_gate(
        "import socket\n\n"
        "def test_sample():\n"
        "    with socket.socket() as listener, socket.socket() as client:\n"
        "        listener.bind(('127.0.0.1', 0))\n"
        "        client.connect(listener.getsockname())\n",
        attempt=1,
    )
    assert connection.exit_code == 1 and connection.facts["failed"] == 1
    assert "ConnectionRefusedError" in connection.facts["output_excerpt"]
    assert _failure_signature([connection]) is None

    conftest = tmp_path / "workspace" / "conftest.py"
    conftest.write_text("def pytest_sessionfinish(session):\n    session.exitstatus = 3\n")
    internal_error = real_pytest_gate(test_failure, attempt=2)
    assert internal_error.exit_code == 3 and internal_error.facts["failed"] == 1
    assert _failure_signature([internal_error]) is None

    # This process-only marker is absent from JUnit and the last 4000 characters.
    conftest.write_text(
        "def pytest_terminal_summary(terminalreporter):\n"
        "    terminalreporter.write_line('INTERNALERROR> diagnostic from plugin')\n"
        "    terminalreporter.write_line('.' * 4100)\n"
    )
    process_error = real_pytest_gate(test_failure, attempt=3)
    assert process_error.exit_code == 1 and process_error.facts["failed"] == 1
    assert "INTERNALERROR" not in process_error.facts["output_excerpt"]
    assert _failure_signature([process_error]) is None


@pytest.mark.parametrize(
    ("failures", "expected_attempts", "stop_reason"),
    [
        (
            [
                "AssertionError: assert 1 == 3",
                "AssertionError: assert 2 == 3",
                "AssertionError: assert 2 == 3",
            ],
            2,
            "repeated_verifier_failure",
        ),
        ([None, None, None, None], 3, None),
    ],
    ids=["changed-then-repeated", "inconclusive-to-cap"],
)
def test_verifier_repair_stage_compares_consecutive_batches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failures: list[str | None],
    expected_attempts: int,
    stop_reason: str | None,
) -> None:
    spec = run_deterministic_validation(PINGPONG_DIR, load_template_manifest()).spec
    assert spec is not None
    gate_attempts: list[int] = []

    def verify(*, attempt: int, **_: Any) -> list[GateEvidence]:
        gate_attempts.append(attempt)
        failure = failures[attempt]
        diagnostics = [{"test": "test_handler", "detail": failure}] if failure else None
        return [
            GateEvidence(
                gate_id="G4",
                name="unit_tests",
                status="fail",
                started_at="2026-12-26T00:00:00Z",
                finished_at="2026-12-26T00:00:01Z",
                command="python -m pytest tests/unit -q",
                exit_code=1,
                facts={"failed": 1, "diagnostics": diagnostics},
            )
        ]

    monkeypatch.setattr(build_module, "run_verifier_gates", verify)
    fixtures = tmp_path / "fixtures"
    fixture_dir = fixtures / "exhausted" / "verifier_repair"
    fixture_dir.mkdir(parents=True)
    finish_response = (
        REPO_ROOT / "fixtures" / "scripted" / "exhausted" / "verifier_repair" / "2.json"
    ).read_text()
    for call in range(1, 4):
        (fixture_dir / f"{call}.json").write_text(finish_response)
    limits = LimitTracker(RunLimits(max_repair_attempts=3))
    limits.begin_stage("verifier_repair")
    store = RunStore(tmp_path / "state.sqlite3")
    store.create_run("run-1", spec.service_name, "scripted", "0.1.0")
    try:
        report = build_module.run_verifier_repair_stage(
            spec=spec,
            workspace=tmp_path,
            policy=WorkspacePolicy(
                service_name=spec.service_name,
                package="pingpong",
                template_version="1",
                template_manifest_digest="unused",
                writable_globs=["src/**/*.py"],
            ),
            stage_config=load_stage_configs()["verifier_repair"],
            store=store,
            run_id="run-1",
            run_dir=tmp_path,
            adapter=ScriptedAdapter(fixtures),
            adapter_name="scripted",
            scenario="exhausted",
            model_alias="scripted",
            limits=limits,
            metrics=HarnessMetrics(),
            redactor=Redactor(),
        )
        assert len(store.list_tool_calls("run-1")) == expected_attempts
        assert gate_attempts == list(range(expected_attempts + 1))
        assert report.repair_attempts == expected_attempts
        assert report.stop_reason == stop_reason
    finally:
        store.close()


def test_repeated_verifier_failure_stops_before_next_repair(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = _write_config(tmp_path, max_repair_attempts=3)
    run_dir, run_id = _approved_run(
        monkeypatch, tmp_path, capsys, scenario="exhausted", config_path=config
    )
    subprocess_calls = {"count": 0}
    calls_lock = threading.Lock()

    def fake_command(
        argv: list[str],
        *,
        display: str,
        cwd: Path,
        env: dict[str, str],
        timeout_s: float,
        redactor: Redactor,
        canonical_workspace: Path | None = None,
    ) -> gate_runner.CommandResult:
        del cwd, env, timeout_s, canonical_workspace
        with calls_lock:
            subprocess_calls["count"] += 1
            call_number = subprocess_calls["count"]
        argv_list = [str(item) for item in argv]
        if "pytest" in argv_list:
            target = argv_list[argv_list.index("pytest") + 1]
            junit_path = Path(argv_list[argv_list.index("--junitxml") + 1])
            if target == "tests/unit":
                classname = "tests.unit.test_publish_pong"
                name = "test_handler_publishes_event_and_returns_accepted"
            else:
                classname = "tests.integration.test_contract"
                name = "test_http_kafka_event_contract_schema"
            junit_path.write_text(
                (
                    '<?xml version="1.0" encoding="utf-8"?>\n'
                    '<testsuite name="pytest" tests="1" failures="1" errors="0" skipped="0">\n'
                    f'  <testcase classname="{classname}" name="{name}">\n'
                    '    <failure message="AssertionError: assert &apos;rejected&apos; '
                    '== &apos;accepted&apos;">'
                    "E       AssertionError: assert &apos;rejected&apos; == &apos;accepted&apos;"
                    "</failure>\n"
                    "  </testcase>\n"
                    "</testsuite>\n"
                ),
                encoding="utf-8",
            )
            output = (
                f"%6|179827578{call_number}.090|FAIL|rdkafka#producer-1| volatile\n"
                f"FAILED {classname}::{name} - "
                "AssertionError: assert 'rejected' == 'accepted'\n"
                f"1 failed in {call_number}.20s\n"
            )
            return gate_runner.CommandResult(
                argv=tuple(argv_list),
                display=display,
                exit_code=1,
                output=redactor.redact_text(output),
                timed_out=False,
            )
        if "ruff" in argv_list and "format" in argv_list:
            output = (
                "Would reformat: "
                "src/pingpong/application/use_cases/publish_pong/handler.py\n"
                f"checked at 2026-12-26T09:03:0{call_number}Z\n"
            )
            return gate_runner.CommandResult(
                argv=tuple(argv_list),
                display=display,
                exit_code=1,
                output=redactor.redact_text(output),
                timed_out=False,
            )
        return gate_runner.CommandResult(
            argv=tuple(argv_list),
            display=display,
            exit_code=0,
            output="All checks passed!\n",
            timed_out=False,
        )

    monkeypatch.setattr(gate_runner, "_run_command", fake_command)
    code, out, err = resume(run_id, capsys)
    assert code == 1, (out, err)
    assert "repeated_verifier_failure" in err
    assert "status: failed" in out
    row = run_row(run_dir, run_id)
    assert row["status"] == "failed"
    assert row["next_stage"] is None
    assert row["error_code"] == "repeated_verifier_failure"
    assert (run_dir / "workspace" / "pingpong").is_dir()
    artifact_list = artifact_paths(run_dir)
    assert "artifacts/builder/build_manifest.json" in artifact_list
    assert "artifacts/verifier_repair/verification_report.json" in artifact_list
    assert "artifacts/release_verify/release_evidence.json" not in artifact_list
    assert not (run_dir / "report.json").exists()
    report = artifact_payload(run_dir, "verifier_repair", "verification_report")
    assert report["status"] == "fail"
    assert report["repair_attempts"] == 1
    assert report["stop_reason"] == "repeated_verifier_failure"
    assert len(report["gates"]) == 3
    assert all(gate["status"] == "fail" for gate in report["gates"])
    for attempt in (0, 1):
        for gate_id in ("G3", "G4", "G5"):
            assert (run_dir / "evidence" / f"attempt-{attempt}" / f"{gate_id}.json").is_file()
    assert not (run_dir / "evidence" / "attempt-2" / "G3.json").exists()
    stop_artifacts = _assert_gate_artifact_hashes(run_dir)
    assert "evidence/attempt-0/G5-integration_tests.xml" in stop_artifacts
    assert "evidence/attempt-1/G5-integration_tests.xml" in stop_artifacts

    conn = connect(run_dir)
    try:
        gate_rows = rows(conn, "SELECT gate_id, status FROM gate_evidence ORDER BY id")
        assert [(item["gate_id"], item["status"]) for item in gate_rows] == [
            ("G3", "fail"),
            ("G4", "fail"),
            ("G5", "fail"),
            ("G3", "fail"),
            ("G4", "fail"),
            ("G5", "fail"),
        ]
        repair_calls = rows(
            conn,
            "SELECT model_call_index FROM model_calls WHERE stage = ? ORDER BY id",
            ("verifier_repair",),
        )
        assert [item["model_call_index"] for item in repair_calls] == [1, 2]
        trace_rows = rows(
            conn,
            "SELECT stage, event, status, error_code FROM trace_events ORDER BY id",
        )
    finally:
        conn.close()
    assert any(
        item["stage"] == "verifier_repair"
        and item["event"] == "gate_result"
        and item["error_code"] == "repeated_verifier_failure"
        for item in trace_rows
    )
    assert any(
        item["stage"] == "verifier_repair"
        and item["event"] == "transition"
        and item["error_code"] == "repeated_verifier_failure"
        for item in trace_rows
    )
    assert not any(item["stage"] == "release_verify" for item in trace_rows)
    aggregate = aggregate_run_metrics([run_dir], kind="test")
    assert aggregate["trace_summary"]["by_error_code"]["repeated_verifier_failure"] >= 2
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "failed"
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_repair_attempts_total",
            stage="verifier_repair",
        )
        == 1.0
    )


@pytest.mark.docker
def test_repair_exhaustion_writes_failed_report_preserves_evidence_and_fails_run(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = _write_config(tmp_path, max_repair_attempts=1)
    run_dir, run_id = _approved_run(
        monkeypatch, tmp_path, capsys, scenario="exhausted", config_path=config
    )
    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 1
    assert "gate_failed" in err
    assert "status: failed" in out
    row = run_row(run_dir, run_id)
    assert row["status"] == "failed"
    assert row["next_stage"] is None
    assert row["error_code"] == "gate_failed"
    assert (run_dir / "workspace" / "pingpong").is_dir()
    assert (run_dir / "artifacts" / "builder" / "build_manifest.json").is_file()
    report = artifact_payload(run_dir, "verifier_repair", "verification_report")
    assert report["status"] == "fail"
    assert report["repair_attempts"] == 1
    assert len(report["gates"]) == 3
    assert all(gate["status"] == "fail" for gate in report["gates"])
    exhaustion_artifacts = _assert_gate_artifact_hashes(run_dir)
    assert "evidence/attempt-0/G5-integration_tests.xml" in exhaustion_artifacts
    assert "evidence/attempt-1/G5-integration_tests.xml" in exhaustion_artifacts

    conn = connect(run_dir)
    try:
        gate_rows = rows(conn, "SELECT gate_id, status FROM gate_evidence ORDER BY id")
        assert [(item["gate_id"], item["status"]) for item in gate_rows] == [
            ("G3", "fail"),
            ("G4", "fail"),
            ("G5", "fail"),
            ("G3", "fail"),
            ("G4", "fail"),
            ("G5", "fail"),
        ]
        repair_calls = rows(
            conn,
            "SELECT model_call_index FROM model_calls WHERE stage = ? ORDER BY id",
            ("verifier_repair",),
        )
        assert [item["model_call_index"] for item in repair_calls] == [1, 2]
    finally:
        conn.close()
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "failed"
    assert metrics_doc["harness_metrics"]["factory_harness_runs_total"]["samples"] == [
        {
            "name": "factory_harness_runs_total",
            "labels": {"mode": "scripted", "outcome": "failed"},
            "value": 1.0,
        }
    ]
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_repair_attempts_total",
            stage="verifier_repair",
        )
        == 1.0
    )
    duration_samples = metrics_doc["harness_metrics"]["factory_harness_run_duration_seconds"][
        "samples"
    ]
    assert any(
        sample["name"] == "factory_harness_run_duration_seconds_count"
        and sample["labels"] == {"mode": "scripted"}
        and sample["value"] == 1.0
        for sample in duration_samples
    )


def test_protected_file_write_fails_builder_without_build_manifest(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = _approved_run(monkeypatch, tmp_path, capsys, scenario="protected-write")
    code, out, err = resume(run_id, capsys)
    assert code == 1
    assert "protected_file_violation" in err
    assert "status: failed" in out
    row = run_row(run_dir, run_id)
    assert row["status"] == "failed"
    assert row["next_stage"] is None
    assert row["error_code"] == "protected_file_violation"
    assert "artifacts/builder/build_manifest.json" not in artifact_paths(run_dir)
    workspace = run_dir / "workspace" / "pingpong"
    readme = workspace / "README.md"
    assert readme.read_text(encoding="utf-8") != "# tampered\n"
    policy = load_workspace_policy(workspace)
    assert check_protected_files(workspace, policy) == []
    conn = connect(run_dir)
    try:
        tool_rows = rows(conn, "SELECT tool_name, status, error_code FROM tool_calls ORDER BY id")
        assert tool_rows == [
            {
                "tool_name": "write_file",
                "status": "failed",
                "error_code": "protected_file_violation",
            }
        ]
        trace = rows(conn, "SELECT event, status, error_code FROM trace_events ORDER BY id")
        assert any(
            item["event"] == "tool_result"
            and item["status"] == "error"
            and item["error_code"] == "protected_file_violation"
            for item in trace
        )
    finally:
        conn.close()
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "failed"


def test_repair_protected_write_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    golden = load_template_manifest()
    validated = run_deterministic_validation(PINGPONG_DIR, golden)
    assert validated.spec is not None
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    structured = json.loads(
        (REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json").read_text(
            encoding="utf-8"
        )
    )["structured"]
    plan = Plan.model_validate(structured["plan"])
    render_dir = tmp_path / "run"
    rendered = render_workspace(
        spec=spec,
        plan=plan,
        manifest=golden,
        run_dir=render_dir,
        redactor=Redactor(),
    )
    workspace = rendered.workspace_root
    policy = load_workspace_policy(workspace)
    store = RunStore(render_dir / "state.sqlite3")
    store.create_run("run-1", "pingpong", "scripted", "0.1.0")
    try:
        limits = LimitTracker(RunLimits())
        limits.begin_stage("verifier_repair")
        metrics = HarnessMetrics()
        metrics.record_stage_started("verifier_repair")

        class _BadRepairAdapter:
            def complete(self, request: ModelRequest) -> ModelResponse:
                return ModelResponse(
                    tool_calls=[
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {"path": "README.md", "content": "tampered"}
                                ),
                            },
                        }
                    ],
                    tokens_in=10,
                    tokens_out=5,
                    finish_reason="tool_calls",
                )

        stage_config = load_stage_configs()["verifier_repair"]
        with pytest.raises(ProtectedFileViolation):
            run_repair_turn(
                failing_gates=[
                    GateEvidence(
                        gate_id="G4",
                        name="unit_tests",
                        status="fail",
                        started_at="2026-12-26T00:00:00Z",
                        finished_at="2026-12-26T00:00:01Z",
                        command="failing",
                        exit_code=1,
                        facts={"output_excerpt": "failed"},
                    )
                ],
                workspace=workspace,
                policy=policy,
                stage_config=stage_config,
                store=store,
                run_id="run-1",
                adapter=_BadRepairAdapter(),
                adapter_name="scripted",
                scenario="default",
                model_alias="scripted",
                limits=limits,
                metrics=metrics,
                redactor=Redactor(),
            )
        assert check_protected_files(workspace, policy) == []
        rows_tool = store.list_tool_calls("run-1")
        assert rows_tool[0]["status"] == "failed"
        assert rows_tool[0]["error_code"] == "protected_file_violation"
    finally:
        store.close()


def test_gate_environment_excludes_factory_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "very-secret-value")
    monkeypatch.setenv("FACTORY_CONFIG", "/secret/factory.toml")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:19092")
    workspace = tmp_path / "workspace"
    env = gate_environment(workspace)
    assert "FACTORY_LLM_API_KEY" not in env
    assert all(not key.startswith("FACTORY_") for key in env)
    assert "very-secret-value" not in env.values()
    assert env["KAFKA_BOOTSTRAP_SERVERS"] == "127.0.0.1:19092"
    assert env["PYTHONPATH"].startswith(str(workspace / "src"))
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


@pytest.mark.parametrize("protocol", ["SASL_PLAINTEXT", "SASL_SSL", "SSL", "TLS"])
def test_gate_environment_hides_sasl_external_kafka_bootstrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, protocol: str
) -> None:
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker.factory.test:30092")
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", protocol)
    env = gate_environment(tmp_path / "workspace")
    assert "KAFKA_BOOTSTRAP_SERVERS" not in env
    assert all(not key.startswith("KAFKA_") for key in env)


def test_gate_environment_keeps_plaintext_kafka_bootstrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:19092")
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    env = gate_environment(tmp_path / "workspace")
    assert env["KAFKA_BOOTSTRAP_SERVERS"] == "127.0.0.1:19092"
    assert all(not key.startswith("KAFKA_") for key in env if key != "KAFKA_BOOTSTRAP_SERVERS")


def test_gate_environment_hides_bootstrap_and_sasl_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker.factory.test:30092")
    monkeypatch.setenv("KAFKA_SASL_MECHANISM", "SCRAM-SHA-512")
    monkeypatch.setenv("KAFKA_SASL_USERNAME", "factory-user")
    monkeypatch.setenv("KAFKA_SASL_PASSWORD", "kafka-secret-password-value")
    env = gate_environment(tmp_path / "workspace")
    assert "KAFKA_BOOTSTRAP_SERVERS" not in env
    assert all(not key.startswith("KAFKA_") for key in env)
    assert "kafka-secret-password-value" not in env.values()


def test_builder_limits_stop_with_limit_exceeded_and_preserve_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cases = [
        (
            "tool_calls",
            {"builder.max_tool_calls": 1},
            "tool_calls",
        ),
        (
            "model_calls",
            {"builder.max_calls": 1},
            "iterations",
        ),
        (
            "tokens",
            {"builder.max_tokens": 100},
            "tokens",
        ),
        (
            "wall_clock",
            {"builder.max_wall_clock_s": 0},
            "wall_clock",
        ),
    ]
    for name, overrides, limit_label in cases:
        case_root = tmp_path / name
        config = _write_config(case_root, **overrides)
        run_dir, run_id = _approved_run(
            monkeypatch, case_root, capsys, scenario="default", config_path=config
        )
        code, out, err = resume(run_id, capsys)
        assert code == 1, (name, out, err)
        assert "limit_exceeded" in err, (name, err)
        row = run_row(run_dir, run_id)
        assert row["status"] == "limit_exceeded"
        assert row["next_stage"] is None
        assert row["error_code"] == "limit_exceeded"
        workspace = run_dir / "workspace" / "pingpong"
        assert workspace.is_dir()
        assert (workspace / "README.md").is_file()
        assert "artifacts/builder/build_manifest.json" not in artifact_paths(run_dir)
        metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
        assert metrics_doc["status"] == "limit_exceeded"
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_limit_hits_total",
                limit=limit_label,
            )
            >= 1
        )
        model_call_samples = metrics_doc["harness_metrics"]["factory_harness_model_calls_total"][
            "samples"
        ]
        assert any(
            sample["labels"] == {"stage": "builder", "adapter": "scripted", "outcome": "success"}
            and sample["value"] == (1.0 if name != "wall_clock" else 0.0)
            for sample in model_call_samples
        )
        for outcome in ("error", "invalid", "cached"):
            assert any(
                sample["labels"] == {"stage": "builder", "adapter": "scripted", "outcome": outcome}
                and sample["value"] == 0.0
                for sample in model_call_samples
            )
        assert metrics_doc["harness_metrics"]["factory_harness_model_call_duration_seconds"][
            "samples"
        ]
        if name == "tokens":
            assert (
                metric_value(
                    metrics_doc,
                    "factory_harness_model_tokens_total",
                    stage="builder",
                    direction="input",
                )
                >= 400
            )
        else:
            assert "factory_harness_model_tokens_total" in metrics_doc["harness_metrics"]
        assert metrics_doc["harness_metrics"]["factory_harness_runs_total"]["samples"] == [
            {
                "name": "factory_harness_runs_total",
                "labels": {"mode": "scripted", "outcome": "limit_exceeded"},
                "value": 1.0,
            }
        ]
        conn = connect(run_dir)
        try:
            trace = rows(conn, "SELECT event, status, error_code FROM trace_events ORDER BY id")
            assert any(
                item["event"] == "limit"
                and item["status"] == "limit_exceeded"
                and item["error_code"] == "limit_exceeded"
                for item in trace
            )
            if name == "model_calls":
                committed = rows(conn, "SELECT tool_name, status FROM tool_calls ORDER BY id")
                assert committed
                assert all(item["status"] == "committed" for item in committed)
        finally:
            conn.close()


@pytest.mark.docker
def test_verifier_repair_limit_exceeded_preserves_manifest_and_gate_evidence(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = _write_config(tmp_path, **{"verifier_repair.max_calls": 1})
    run_dir, run_id = _approved_run(
        monkeypatch, tmp_path, capsys, scenario="repair", config_path=config
    )
    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 1
    assert "limit_exceeded" in err
    row = run_row(run_dir, run_id)
    assert row["status"] == "limit_exceeded"
    assert row["error_code"] == "limit_exceeded"
    assert row["next_stage"] is None
    assert (run_dir / "artifacts" / "builder" / "build_manifest.json").is_file()
    assert "artifacts/verifier_repair/verification_report.json" not in artifact_paths(run_dir)
    conn = connect(run_dir)
    try:
        gate_rows = rows(conn, "SELECT gate_id, status FROM gate_evidence ORDER BY id")
        assert [(item["gate_id"], item["status"]) for item in gate_rows] == [
            ("G3", "fail"),
            ("G4", "fail"),
            ("G5", "fail"),
        ]
        repair_tools = rows(
            conn,
            "SELECT tool_name, status FROM tool_calls WHERE stage = ? ORDER BY id",
            ("verifier_repair",),
        )
        assert repair_tools == [{"tool_name": "write_file", "status": "committed"}]
    finally:
        conn.close()
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "limit_exceeded"
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_limit_hits_total",
            limit="iterations",
        )
        >= 1
    )


@contextmanager
def _live_stub() -> Generator[tuple[str, list[dict[str, Any]]]]:
    scripted = REPO_ROOT / "fixtures" / "scripted" / "default"
    spec_gate = json.loads((scripted / "spec_gate" / "1.json").read_text(encoding="utf-8"))[
        "structured"
    ]
    planner = json.loads((scripted / "planner" / "1.json").read_text(encoding="utf-8"))[
        "structured"
    ]
    builder_responses = [
        json.loads((scripted / "builder" / f"{index}.json").read_text(encoding="utf-8"))
        for index in (1, 2)
    ]
    calls: list[dict[str, Any]] = []
    state = {"builder_index": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            schema = (body.get("response_format") or {}).get("json_schema", {}).get("schema", {})
            properties = set((schema.get("properties") or {}).keys())
            if "findings" in properties:
                stage = "spec_gate"
                structured = spec_gate
                message: dict[str, Any] = {
                    "role": "assistant",
                    "content": json.dumps(structured),
                }
                finish_reason = "stop"
            elif "plan" in properties:
                stage = "planner"
                structured = planner
                message = {"role": "assistant", "content": json.dumps(structured)}
                finish_reason = "stop"
            elif "tools" in body:
                stage = "builder"
                index = min(state["builder_index"], len(builder_responses) - 1)
                state["builder_index"] += 1
                fixture = builder_responses[index]
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": fixture["tool_calls"],
                }
                finish_reason = "tool_calls"
            else:
                self.send_response(500)
                self.end_headers()
                return
            calls.append(
                {
                    "path": self.path,
                    "model": body.get("model"),
                    "authorization": self.headers.get("Authorization"),
                    "stage": stage,
                    "has_tools": "tools" in body,
                }
            )
            payload = json.dumps(
                {
                    "choices": [{"message": message, "finish_reason": finish_reason}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10},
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


@pytest.mark.docker
def test_live_openai_compatible_resume_runs_builder_and_verifier_without_code_changes(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    api_key = "live-build-secret-value"
    with _live_stub() as (base_url, calls):
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
        monkeypatch.setenv("FACTORY_SCENARIO", "default")
        monkeypatch.setenv("FACTORY_LLM_MODEL", "stub-alias")
        monkeypatch.setenv("FACTORY_LLM_BASE_URL", base_url)
        monkeypatch.setenv("FACTORY_LLM_API_KEY", api_key)
        run_code = main(["run", str(PINGPONG_DIR)])
        run_output = capsys.readouterr()
        assert run_code == 0, run_output
        run_id = next(
            line.split(": ", 1)[1]
            for line in run_output.out.splitlines()
            if line.startswith("run_id: ")
        )
        assert "status: paused_for_approval" in run_output.out
        assert [call["stage"] for call in calls] == ["spec_gate", "planner"]

        approve_code = main(["approve", run_id, "--by", "LiveApprover", "--note", "live build ok"])
        approve_output = capsys.readouterr()
        assert approve_code == 0, approve_output
        assert "status: approved_pending_builder" in approve_output.out
        assert [call["stage"] for call in calls] == ["spec_gate", "planner"]

        monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", kafka_bootstrap)
        monkeypatch.setattr(
            resume_module,
            "make_release_target",
            lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
        )
        resume_code = main(["run", "--resume", run_id])
        resume_output = capsys.readouterr()

    assert resume_code == 0, resume_output
    assert "status: completed" in resume_output.out
    assert "report: report.json" in resume_output.out
    assert [call["stage"] for call in calls] == ["spec_gate", "planner", "builder", "builder"]
    assert all(call["path"] == "/v1/chat/completions" for call in calls)
    assert all(call["model"] == "stub-alias" for call in calls)
    assert all(call["authorization"] == f"Bearer {api_key}" for call in calls)
    assert all(call["has_tools"] is False for call in calls[:2])
    assert all(call["has_tools"] is True for call in calls[2:])

    run_dir = runs_dir / run_id
    row = run_row(run_dir, run_id)
    assert row["status"] == "completed"
    assert row["next_stage"] is None
    assert row["mode"] == "live"
    assert row["error_code"] is None
    assert (run_dir / "report.json").is_file()
    assert json.loads((run_dir / "report.json").read_text(encoding="utf-8"))["overall"] == "pass"
    assert (run_dir / "artifacts" / "builder" / "build_manifest.json").is_file()
    assert (run_dir / "artifacts" / "verifier_repair" / "verification_report.json").is_file()
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["mode"] == "live"
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_model_calls_total",
            stage="builder",
            adapter="openai_compatible",
            outcome="success",
        )
        == 2.0
    )
    trace_rows = [
        json.loads(line)
        for line in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert trace_rows
    assert all(tuple(item) == TRACE_FIELDS for item in trace_rows)

    combined_output = (
        run_output.out
        + run_output.err
        + approve_output.out
        + approve_output.err
        + resume_output.out
        + resume_output.err
    )
    assert api_key not in combined_output
    for path in sorted(runs_dir.rglob("*")):
        if path.is_file():
            assert api_key.encode() not in path.read_bytes(), f"secret leaked in {path}"
