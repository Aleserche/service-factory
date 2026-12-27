from __future__ import annotations

import contextlib
import copy
import importlib.util
import json
import os
import shutil
import stat
import subprocess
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
from service_factory.approvals import (
    ApprovalArtifact,
    ApprovalReplayError,
    compute_run_digests,
    import_recorded_approval,
)
from service_factory.cli import main
from service_factory.config import FactoryConfig
from service_factory.publication import (
    PUBLISHED_RUN_FILES,
    PublicationError,
    PublicationScanError,
    publish_run_snapshot,
    require_clean_published_tree,
    scan_published_tree,
)
from service_factory.release.scope import target_scope_digest

APPROVAL_FIXTURE = REPO_ROOT / "approvals" / "pingpong-demo.json"
PUBLISHED_PINGPONG = REPO_ROOT / "docs" / "runs" / "pingpong"
LOCAL_SCOPE_DIGEST = target_scope_digest(FactoryConfig())


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)
    # The demo configures its broker directly; restore the session's original setting.
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", os.environ.get("KAFKA_BOOTSTRAP_SERVERS", ""))


def _report_document(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = copy.deepcopy(
        json.loads((PUBLISHED_PINGPONG / "report.json").read_text(encoding="utf-8"))
    )
    document.update(overrides)
    return document


def _write_fake_run(run_dir: Path, *, report: dict[str, Any] | None = None) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    report_document = report if report is not None else _report_document()
    (run_dir / "report.json").write_text(
        json.dumps(report_document),
        encoding="utf-8",
    )
    (run_dir / "report.md").write_text("# Report\n", encoding="utf-8")
    (run_dir / "trace.jsonl").write_text("{}\n", encoding="utf-8")
    metrics_document = json.loads((PUBLISHED_PINGPONG / "metrics.json").read_text(encoding="utf-8"))
    metrics_document["run_id"] = report_document.get("run_id", metrics_document["run_id"])
    (run_dir / "metrics.json").write_text(json.dumps(metrics_document), encoding="utf-8")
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
    assert artifact.schema_version == "2"
    assert artifact.target_scope_digest == LOCAL_SCOPE_DIGEST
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
        f"workspace: {run_dir.resolve()}/workspace\n"
        "cache: /home/alice/.cache/uv/foo\n"
        "private: /opt/private/path\n",
        encoding="utf-8",
    )
    destination = tmp_path / "docs" / "runs" / "demo"
    destination.mkdir(parents=True)
    (destination / "stale.txt").write_text("stale\n", encoding="utf-8")
    (destination / "stale-dir").mkdir()
    (destination / "stale-dir" / "old.txt").write_text("old\n", encoding="utf-8")
    written = publish_run_snapshot(run_dir, destination, redactor=Redactor())

    assert sorted(path.name for path in written) == sorted(PUBLISHED_RUN_FILES)
    report_md = (destination / "report.md").read_text(encoding="utf-8")
    for forbidden in (
        "supersecretvalue",
        "kafka.internal",
        str(run_dir.resolve()),
        "/home/alice",
        "/opt/private",
    ):
        assert forbidden not in report_md, forbidden
    assert "[REDACTED]" in report_md
    assert report_md.count("<path>") >= 2
    assert "runs/demo-run/workspace" in report_md
    for path in written:
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert not (destination / "stale.txt").exists()
    assert not (destination / "stale-dir").exists()
    assert scan_published_tree(destination) == []


def test_publication_mid_write_failure_preserves_existing_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import service_factory.publication as publication

    run_dir = tmp_path / "runs" / "new-run"
    _write_fake_run(run_dir)
    destination = tmp_path / "docs" / "runs" / "demo"
    destination.mkdir(parents=True)
    (destination / "report.md").write_text("old-report\n", encoding="utf-8")
    (destination / "metrics.prom").write_text("old-metrics\n", encoding="utf-8")

    original_write = publication._write_published_file

    def failing_write(path: Path, content: str) -> None:
        if path.name == "metrics.prom":
            raise OSError("simulated disk failure")
        original_write(path, content)

    monkeypatch.setattr(publication, "_write_published_file", failing_write)
    with pytest.raises(OSError, match="simulated disk failure"):
        publish_run_snapshot(run_dir, destination)
    assert (destination / "report.md").read_text(encoding="utf-8") == "old-report\n"
    assert (destination / "metrics.prom").read_text(encoding="utf-8") == "old-metrics\n"
    assert sorted(path.name for path in destination.iterdir()) == [
        "metrics.prom",
        "report.md",
    ]
    assert sorted(path.name for path in destination.parent.iterdir()) == ["demo"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"overall": "fail"},
        {"mode": "live"},
        {"target": {"kind": "kubernetes", "namespace": "demo-test"}},
        {"manual_edits": {"count": 1, "entries": ["x"]}},
    ],
)
def test_publication_rejects_failed_live_kubernetes_and_manual_edit_reports(
    tmp_path: Path, overrides: dict[str, Any]
) -> None:
    run_dir = tmp_path / "runs" / "bad-run"
    _write_fake_run(run_dir, report=_report_document(**overrides))
    with pytest.raises(PublicationError):
        publish_run_snapshot(run_dir, tmp_path / "published")


def test_publication_rejects_missing_failed_or_invalid_gate_evidence(tmp_path: Path) -> None:
    base = _report_document()
    one_gate = copy.deepcopy(base)
    one_gate["gates"] = [base["gates"][0]]
    failed_gate = copy.deepcopy(base)
    failed_gate["gates"][3]["status"] = "fail"
    invalid_facts = copy.deepcopy(base)
    invalid_facts["gates"][0]["facts"] = {"verdict_status": "pass"}
    swapped = copy.deepcopy(base)
    swapped["gates"][0], swapped["gates"][1] = swapped["gates"][1], swapped["gates"][0]
    for index, report in enumerate((one_gate, failed_gate, invalid_facts, swapped)):
        run_dir = tmp_path / f"runs/bad-{index}"
        _write_fake_run(run_dir, report=report)
        with pytest.raises(PublicationError):
            publish_run_snapshot(run_dir, tmp_path / f"published-{index}")


@pytest.mark.parametrize(
    "mutation",
    [
        "failed_status",
        "missing_harness_metrics",
        "limit_hit",
        "run_id_mismatch",
        "manual_edits",
    ],
)
def test_publication_rejects_invalid_metrics_metadata(tmp_path: Path, mutation: str) -> None:
    run_dir = tmp_path / "runs" / "bad-metrics"
    _write_fake_run(run_dir)
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    if mutation == "failed_status":
        metrics["status"] = "failed"
    elif mutation == "missing_harness_metrics":
        metrics.pop("harness_metrics")
    elif mutation == "limit_hit":
        metrics["harness_metrics"]["factory_harness_limit_hits_total"]["samples"][0]["value"] = 1.0
    elif mutation == "run_id_mismatch":
        metrics["run_id"] = "different-run-id"
    elif mutation == "manual_edits":
        metrics["manual_edits"] = 1
    (run_dir / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    with pytest.raises(PublicationError):
        publish_run_snapshot(run_dir, tmp_path / "published")


def test_publication_rejects_missing_artifacts_without_touching_existing_destination(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "runs" / "missing-run"
    _write_fake_run(run_dir)
    (run_dir / "metrics.prom").unlink()
    destination = tmp_path / "published"
    destination.mkdir()
    (destination / "report.md").write_text("keep\n", encoding="utf-8")
    with pytest.raises(PublicationError, match="metrics.prom"):
        publish_run_snapshot(run_dir, destination)
    assert (destination / "report.md").read_text(encoding="utf-8") == "keep\n"


def test_published_tree_scan_detects_private_material_kubeconfig_and_machine_paths(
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
        "path.txt": "cache /home/alice/.cache/uv/foo\n",
        "opt.txt": "binary /opt/private/path\n",
    }
    for name, content in samples.items():
        (tree / name).write_text(content, encoding="utf-8")
    findings = scan_published_tree(tree)
    codes = {finding.code for finding in findings}
    assert "secret_detected" in codes
    assert "private_address_detected" in codes
    assert "private_key_detected" in codes
    assert "kubeconfig_detected" in codes
    assert "machine_path_detected" in codes
    assert all("abcdef123456" not in finding.format() for finding in findings)
    with pytest.raises(PublicationScanError):
        require_clean_published_tree(tree)


def test_publication_refuses_unredacted_private_key(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "key-run"
    _write_fake_run(run_dir)
    (run_dir / "report.md").write_text("# Report\n-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
    destination = tmp_path / "published"
    with pytest.raises(PublicationScanError, match="private_key_detected"):
        publish_run_snapshot(run_dir, destination)
    assert not destination.exists()


def test_public_demo_docs_license_and_published_pingpong_are_complete() -> None:
    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert license_text.startswith("MIT License\n")
    assert "Copyright (c) 2026" in license_text

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for expected in (
        "make demo",
        "make publish-pingpong",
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
    assert report["mode"] == "scripted"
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
    code = demo.main(["--repo-root", str(repo), "--publish"])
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
        demo.run_demo(repo, kafka_bootstrap="127.0.0.1:1", publish=True)
    assert not (repo / "docs" / "runs" / "pingpong").exists()


def test_demo_script_publish_is_opt_in_and_happy_path_publishes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    demo = _load_demo_module()
    repo = tmp_path / "repo"
    (repo / "specs" / "pingpong").mkdir(parents=True)
    (repo / "approvals").mkdir(parents=True)
    (repo / "approvals" / "pingpong-demo.json").write_text("{}", encoding="utf-8")
    (repo / "config").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "config" / "factory.toml", repo / "config" / "factory.toml")
    run_dir = repo / "runs" / "fake-run"
    _write_fake_run(run_dir)

    @contextlib.contextmanager
    def fake_kafka() -> Generator[str]:
        yield "127.0.0.1:1"

    def fake_cli(argv: list[str]) -> tuple[int, str, str]:
        if argv[0] == "run" and "--resume" not in argv:
            return 0, "run_id: fake-run\nstatus: paused_for_approval\n", ""
        if argv[0] == "approve":
            return 0, "run_id: fake-run\nstatus: approved_pending_builder\n", ""
        if argv[0] == "run" and "--resume" in argv:
            return 0, "overall: pass\n", ""
        raise AssertionError(argv)

    monkeypatch.setattr(demo, "_kafka_broker", fake_kafka)
    monkeypatch.setattr(demo, "_invoke_cli", fake_cli)
    assert demo.main(["--repo-root", str(repo)]) == 0
    captured = capsys.readouterr()
    assert not (repo / "docs" / "runs" / "pingpong").exists()
    assert "published:" not in captured.out

    assert demo.main(["--repo-root", str(repo), "--publish"]) == 0
    captured = capsys.readouterr()
    assert "published: docs/runs/pingpong" in captured.out
    destination = repo / "docs" / "runs" / "pingpong"
    assert sorted(path.name for path in destination.iterdir()) == sorted(PUBLISHED_RUN_FILES)
    assert require_clean_published_tree(destination) is None


@pytest.mark.parametrize(
    "exception",
    [
        OSError("docker unavailable"),
        subprocess.TimeoutExpired(cmd=["docker", "run"], timeout=1),
        KeyboardInterrupt(),
    ],
    ids=["oserror", "timeout", "keyboard-interrupt"],
)
def test_start_kafka_does_not_remove_container_when_docker_run_raises(
    exception: BaseException, monkeypatch: pytest.MonkeyPatch
) -> None:
    demo = _load_demo_module()
    commands: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(command: list[str], **kwargs: Any) -> Result:
        commands.append(list(command))
        if command[:2] == ["docker", "run"]:
            raise exception
        return Result()

    monkeypatch.setattr(demo.subprocess, "run", fake_run)
    monkeypatch.setattr(demo, "_free_port", lambda: 45678)
    monkeypatch.setattr(
        demo,
        "_broker_ready",
        lambda bootstrap: (_ for _ in ()).throw(AssertionError("readiness must not be polled")),
    )
    with pytest.raises(type(exception)) as excinfo:
        with demo._kafka_broker():
            pytest.fail("broker unexpectedly started")
    assert excinfo.value is exception
    assert [command[1] for command in commands] == ["run", "ps"]


@pytest.mark.parametrize("interrupt_at", ["launch", "readiness", "body"])
def test_kafka_broker_cleans_up_owned_container(
    interrupt_at: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    demo = _load_demo_module()
    commands: list[list[str]] = []
    owned_id = "a" * 64

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs["capture_output"] is True
        commands.append(list(command))
        if command[1] == "run":
            if interrupt_at == "launch":
                raise KeyboardInterrupt()
            return subprocess.CompletedProcess(command, 0, f"{owned_id}\n", "")
        if command[1] == "ps":
            run = commands[0]
            ownership_label = run[run.index("--label") + 1]
            assert "=" in ownership_label
            assert command[command.index("--filter") + 1] == f"label={ownership_label}"
            assert "--all" in command and "--no-trunc" in command
            return subprocess.CompletedProcess(command, 0, f"{owned_id}\n", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    def fake_ready(bootstrap: str) -> bool:
        assert bootstrap == "127.0.0.1:45678"
        if interrupt_at == "readiness":
            raise KeyboardInterrupt()
        return True

    monkeypatch.setattr(demo.subprocess, "run", fake_run)
    monkeypatch.setattr(demo, "_free_port", lambda: 45678)
    monkeypatch.setattr(demo, "_broker_ready", fake_ready)
    with pytest.raises(KeyboardInterrupt):
        with demo._kafka_broker() as broker:
            assert interrupt_at == "body"
            assert broker == "127.0.0.1:45678"
            raise KeyboardInterrupt()
    assert [command[1] for command in commands] == ["run", "ps", "rm"]
    assert commands[-1] == ["docker", "rm", "-f", owned_id]


def test_start_kafka_nonzero_run_does_not_remove_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    demo = _load_demo_module()
    commands: list[list[str]] = []

    class Result:
        returncode = 1
        stdout = ""
        stderr = (
            'Error response from daemon: Conflict. The container name "/existing" '
            "is already in use\n"
        )

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        commands.append(list(command))
        if command[1] == "ps":
            run = commands[0]
            ownership_label = run[run.index("--label") + 1]
            assert command[command.index("--filter") + 1] == f"label={ownership_label}"
            return subprocess.CompletedProcess(command, 0, "", "")
        return Result()

    def unexpected_ready(bootstrap: str) -> bool:
        raise AssertionError("readiness must not be polled after a failed docker run")

    monkeypatch.setattr(demo.subprocess, "run", fake_run)
    monkeypatch.setattr(demo, "_free_port", lambda: 45678)
    monkeypatch.setattr(demo, "_broker_ready", unexpected_ready)
    with pytest.raises(demo.DemoError, match="already in use") as excinfo:
        with demo._kafka_broker():
            pytest.fail("broker unexpectedly started")
    assert "failed to start local Kafka container" in str(excinfo.value)
    assert [command[1] for command in commands] == ["run", "ps"]


def test_eval_script_orders_required_steps_and_fails_on_first_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eval_script = _load_script_module("service_factory_eval_script", "eval.py")
    steps = eval_script.eval_steps()
    assert [step.name for step in steps] == [
        "offline PingPong demo",
        "Docker-backed evaluation suite (echo-chain end-to-end, fault suite 3/3, "
        "metrics coverage, five consecutive runs, release/report and target tests)",
        "published evidence scan",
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
    assert commands[1] == ("uv", "run", "pytest", "-q", "-m", "docker")

    commands.clear()

    def successful_run(command: tuple[str, ...], **kwargs: Any) -> Result:
        commands.append(command)
        return Result(0)

    monkeypatch.setattr(eval_script.subprocess, "run", successful_run)
    assert eval_script.run_eval(tmp_path) == 0
    assert commands == [step.command for step in steps]
    assert commands[2] == (
        "uv",
        "run",
        "python",
        "scripts/scan_published.py",
        "docs/runs",
    )


def test_publication_module_has_no_machine_path_dependency(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "nested" / "run-1"
    _write_fake_run(run_dir)
    (run_dir / "report.md").write_text(f"run at {run_dir.resolve()}\n", encoding="utf-8")
    destination = tmp_path / "published"
    publish_run_snapshot(run_dir, destination)
    content = (destination / "report.md").read_text(encoding="utf-8")
    assert str(run_dir.resolve()) not in content
    assert os.path.basename(str(run_dir)) in content


def test_committed_demo_approval_fixture_is_rejected_for_live_runs(tmp_path: Path) -> None:
    run_id = "live-run"
    run_dir = tmp_path / "runs" / run_id
    with RunStore(run_dir / "state.sqlite3") as store:
        store.create_run(
            run_id,
            service_name="pingpong",
            mode="live",
            factory_version="0.1.0",
            status="paused_for_approval",
            next_stage="human_gate",
            config={},
        )
        with pytest.raises(ApprovalReplayError, match="live runs require fresh"):
            import_recorded_approval(
                store,
                run_dir,
                run_id,
                APPROVAL_FIXTURE,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
            )
        assert store.latest_approval(run_id) is None
        assert store.get_run(run_id)["status"] == "paused_for_approval"
