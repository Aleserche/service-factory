from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import stat
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from build_helpers import (
    PINGPONG_DIR,
    REPO_ROOT,
    clean_factory_env,
    configure_scripted,
    run_id_from_output,
)
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from service_factory.approvals import ApprovalArtifact, compute_run_digests
from service_factory.cli import main
from service_factory.publication import (
    PUBLISHED_RUN_FILES,
    PublicationError,
    PublicationScanError,
    publish_run_snapshot,
    require_clean_published_tree,
    scan_published_tree,
)

APPROVAL_FIXTURE = REPO_ROOT / "approvals" / "pingpong-demo.json"
PUBLISHED_PINGPONG = REPO_ROOT / "docs" / "runs" / "pingpong"


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def _report_document(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "overall": "pass",
        "gates": [{"gate_id": "G1", "name": "spec_validated", "status": "pass"}],
        "manual_edits": {"count": 0, "entries": []},
    }
    document.update(overrides)
    return document


def _write_fake_run(run_dir: Path, *, report: dict[str, Any] | None = None) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "report.json").write_text(
        json.dumps(report if report is not None else _report_document()),
        encoding="utf-8",
    )
    (run_dir / "report.md").write_text("# Report\n", encoding="utf-8")
    (run_dir / "trace.jsonl").write_text("{}\n", encoding="utf-8")
    (run_dir / "metrics.json").write_text("{}\n", encoding="utf-8")
    (run_dir / "metrics.prom").write_text("# empty\n", encoding="utf-8")


def _load_script_module(module_name: str, file_name: str) -> Any:
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = REPO_ROOT / "scripts" / file_name
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _load_demo_module() -> Any:
    return _load_script_module("service_factory_demo_script", "demo.py")


def test_committed_demo_approval_matches_digests_and_drift_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_scripted(monkeypatch, tmp_path)
    code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()
    assert code == 0, captured
    run_id = run_id_from_output(captured.out)
    run_dir = tmp_path / "runs" / run_id

    artifact = ApprovalArtifact.model_validate(
        json.loads(APPROVAL_FIXTURE.read_text(encoding="utf-8"))
    )
    assert artifact.decision == "yes"
    assert artifact.approver == "DemoApproval"
    with RunStore(run_dir / "state.sqlite3") as store:
        digests = compute_run_digests(store, run_dir, run_id)
    for field in (
        "spec_digest",
        "plan_digest",
        "dod_digest",
        "template_manifest_digest",
        "factory_version",
    ):
        assert getattr(artifact, field) == getattr(digests, field), field

    drifted = artifact.model_dump(mode="json")
    drifted["plan_digest"] = "sha256:" + "0" * 64
    drifted_path = tmp_path / "drifted-approval.json"
    drifted_path.write_text(json.dumps(drifted), encoding="utf-8")
    code = main(["approve", run_id, "--from-artifact", str(drifted_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_digest_mismatch" in captured.err

    code = main(["approve", run_id, "--from-artifact", str(APPROVAL_FIXTURE)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: approved_pending_builder" in captured.out


def test_publication_sanitizes_paths_and_sensitive_text_and_sets_mode(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "runs" / "demo-run"
    _write_fake_run(run_dir)
    (run_dir / "report.md").write_text(
        "# Report\n\n"
        "token: supersecretvalue\n"
        "broker: kafka.internal\n"
        f"workspace: {run_dir.resolve()}/workspace\n",
        encoding="utf-8",
    )
    destination = tmp_path / "docs" / "runs" / "demo"
    written = publish_run_snapshot(run_dir, destination, redactor=Redactor())

    assert sorted(path.name for path in written) == sorted(PUBLISHED_RUN_FILES)
    report_md = (destination / "report.md").read_text(encoding="utf-8")
    assert "supersecretvalue" not in report_md
    assert "kafka.internal" not in report_md
    assert "[REDACTED]" in report_md
    assert str(run_dir.resolve()) not in report_md
    assert "runs/demo-run/workspace" in report_md
    for path in written:
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert scan_published_tree(destination) == []

    stale = destination / "stale.txt"
    stale.write_text("stale\n", encoding="utf-8")
    publish_run_snapshot(run_dir, destination, redactor=Redactor())
    assert not stale.exists()


@pytest.mark.parametrize(
    "report",
    [
        _report_document(overall="fail"),
        _report_document(gates=[{"gate_id": "G1", "status": "fail"}]),
        _report_document(gates=[]),
        _report_document(manual_edits={"count": 1, "entries": ["x"]}),
    ],
)
def test_publication_rejects_failed_gate_or_manual_edits(
    tmp_path: Path, report: dict[str, Any]
) -> None:
    run_dir = tmp_path / "runs" / "bad-run"
    _write_fake_run(run_dir, report=report)
    with pytest.raises(PublicationError):
        publish_run_snapshot(run_dir, tmp_path / "published")


def test_publication_rejects_missing_artifacts_and_never_writes_partial_dest(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "runs" / "missing-run"
    _write_fake_run(run_dir)
    (run_dir / "metrics.prom").unlink()
    destination = tmp_path / "published"
    with pytest.raises(PublicationError, match="metrics.prom"):
        publish_run_snapshot(run_dir, destination)
    assert not destination.exists()


def test_published_tree_scan_detects_private_material_and_kubeconfig(
    tmp_path: Path,
) -> None:
    tree = tmp_path / "docs" / "runs"
    tree.mkdir(parents=True)
    (tree / "ok.json").write_text('{"overall": "pass"}\n', encoding="utf-8")
    assert scan_published_tree(tree) == []
    require_clean_published_tree(tree)

    samples = {
        "secret.txt": "api_key: abcdef123456\n",
        "private.txt": "host 192.168.10.20\n",
        "host.txt": "http://svc.cluster.local\n",
        "pem.txt": "-----BEGIN RSA PRIVATE KEY-----\n",
        "kube.yaml": "apiVersion: v1\nkind: Config\n",
    }
    for name, content in samples.items():
        (tree / name).write_text(content, encoding="utf-8")
    findings = scan_published_tree(tree)
    codes = {finding.code for finding in findings}
    assert "secret_detected" in codes
    assert "private_address_detected" in codes
    assert "private_key_detected" in codes
    assert "kubeconfig_detected" in codes
    assert all("abcdef123456" not in finding.format() for finding in findings)
    with pytest.raises(PublicationScanError):
        require_clean_published_tree(tree)


def test_publication_refuses_unredacted_private_key(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "key-run"
    _write_fake_run(run_dir)
    (run_dir / "report.md").write_text("# Report\n-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
    with pytest.raises(PublicationScanError, match="private_key_detected"):
        publish_run_snapshot(run_dir, tmp_path / "published")


def test_public_demo_docs_license_and_published_pingpong_are_complete() -> None:
    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert license_text.startswith("MIT License\n")
    assert "Copyright (c) 2026" in license_text

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for expected in (
        "make demo",
        "make check",
        "make eval",
        "LocalTarget",
        "Scripted and live modes",
        "Approval workflow",
        "docs/runs/pingpong/",
        "github.com/aleserche/service-factory",
    ):
        assert expected in readme, expected

    files = sorted(path.name for path in PUBLISHED_PINGPONG.iterdir())
    assert files == sorted(PUBLISHED_RUN_FILES)
    report = json.loads((PUBLISHED_PINGPONG / "report.json").read_text(encoding="utf-8"))
    assert report["overall"] == "pass"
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
    assert all(gate["status"] == "pass" for gate in report["gates"])
    metrics = json.loads((PUBLISHED_PINGPONG / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["status"] == "completed"
    prom = (PUBLISHED_PINGPONG / "metrics.prom").read_text(encoding="utf-8")
    assert report["run_id"] not in prom
    require_clean_published_tree(PUBLISHED_PINGPONG)
    combined = "".join(
        (PUBLISHED_PINGPONG / name).read_text(encoding="utf-8") for name in PUBLISHED_RUN_FILES
    )
    assert "/home/" not in combined


def test_demo_script_exits_nonzero_and_does_not_publish_on_failed_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    demo = _load_demo_module()
    repo = tmp_path / "repo"
    (repo / "specs" / "pingpong").mkdir(parents=True)
    (repo / "approvals").mkdir(parents=True)
    (repo / "approvals" / "pingpong-demo.json").write_text("{}", encoding="utf-8")
    run_dir = repo / "runs" / "fake-run"
    _write_fake_run(run_dir, report=_report_document(overall="fail"))

    @contextlib.contextmanager
    def fake_kafka() -> Generator[str]:
        yield "127.0.0.1:1"

    def fake_cli(argv: list[str]) -> tuple[int, str, str]:
        if argv[0] == "run" and "--resume" not in argv:
            return 0, "run_id: fake-run\nstatus: paused_for_approval\n", ""
        if argv[0] == "approve":
            return 0, "run_id: fake-run\nstatus: approved_pending_builder\n", ""
        if argv[0] == "run" and "--resume" in argv:
            return 0, "overall: fail\n", ""
        raise AssertionError(argv)

    monkeypatch.setattr(demo, "_kafka_broker", fake_kafka)
    monkeypatch.setattr(demo, "_invoke_cli", fake_cli)
    code = demo.main(["--repo-root", str(repo)])
    captured = capsys.readouterr()
    assert code == 1
    assert "overall status is not pass" in captured.err
    assert not (repo / "docs" / "runs" / "pingpong").exists()


def test_demo_script_detects_approval_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    demo = _load_demo_module()
    repo = tmp_path / "repo"
    (repo / "specs" / "pingpong").mkdir(parents=True)
    (repo / "approvals").mkdir(parents=True)
    (repo / "approvals" / "pingpong-demo.json").write_text("{}", encoding="utf-8")
    run_dir = repo / "runs" / "fake-run"
    _write_fake_run(run_dir)

    def fake_cli(argv: list[str]) -> tuple[int, str, str]:
        if argv[0] == "run" and "--resume" not in argv:
            return 0, "run_id: fake-run\n", ""
        if argv[0] == "approve":
            return 1, "", "error: approval_digest_mismatch: drift\n"
        raise AssertionError(argv)

    monkeypatch.setattr(demo, "_invoke_cli", fake_cli)
    with pytest.raises(demo.DemoError, match="refresh"):
        demo.run_demo(repo, kafka_bootstrap="127.0.0.1:1")
    assert not (repo / "docs" / "runs" / "pingpong").exists()


def test_publication_module_has_no_machine_path_dependency(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "nested" / "run-1"
    _write_fake_run(run_dir)
    (run_dir / "report.md").write_text(f"run at {run_dir.resolve()}\n", encoding="utf-8")
    destination = tmp_path / "published"
    publish_run_snapshot(run_dir, destination)
    content = (destination / "report.md").read_text(encoding="utf-8")
    assert str(run_dir.resolve()) not in content
    assert os.path.basename(str(run_dir)) in content


def test_eval_script_orders_required_steps_and_fails_on_first_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eval_script = _load_script_module("service_factory_eval_script", "eval.py")
    steps = eval_script.eval_steps()
    assert [step.name for step in steps] == [
        "offline PingPong demo",
        "scripted echo-chain LocalTarget end-to-end",
        "fault suite 3/3",
        "harness metrics coverage",
        "five consecutive LocalTarget runs",
    ]
    commands: list[tuple[str, ...]] = []

    class Result:
        def __init__(self, returncode: int) -> None:
            self.returncode = returncode

    def fake_run(command: tuple[str, ...], **kwargs: Any) -> Result:
        assert kwargs["cwd"] == tmp_path
        assert not any(key.startswith(("FACTORY_", "KAFKA_")) for key in kwargs["env"])
        commands.append(command)
        return Result(0 if len(commands) == 1 else 2)

    monkeypatch.setattr(eval_script.subprocess, "run", fake_run)
    assert eval_script.run_eval(tmp_path) == 2
    assert len(commands) == 2
    assert commands[0] == ("make", "demo")


def test_public_approval_fixture_is_not_used_for_live_runs() -> None:
    artifact_text = APPROVAL_FIXTURE.read_text(encoding="utf-8")
    assert '"decision": "yes"' in artifact_text
    assert "approval_replay_rejected" not in artifact_text
    # The live rejection path is enforced by import_recorded_approval and covered by
    # test_approvals.py::test_import_recorded_approval_rejects_live_runs.
    assert "live runs require fresh recorded human approval" in (
        REPO_ROOT / "packages" / "factory" / "src" / "service_factory" / "approvals.py"
    ).read_text(encoding="utf-8")
