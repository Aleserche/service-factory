from __future__ import annotations

import json
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import pytest
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.redaction import Redactor
from service_factory.gates import runner as gate_runner
from service_factory.gates.runner import CommandResult


def _make_workspace_at(workspace: Path) -> Path:
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (workspace / "tests" / "unit").mkdir(parents=True)
    return workspace


def _make_canonical_workspace(tmp_path: Path, *parts: str) -> Path:
    canonical_parts = parts or ("workspace", "demo")
    return _make_workspace_at(tmp_path.joinpath(*canonical_parts))


def _make_room(tmp_path: Path, canonical: Path) -> Path:
    room = tmp_path / "run" / ".gate-rooms" / "G4" / canonical.name
    return _make_workspace_at(room)


def _read_log(run_dir: Path, gate: Any) -> str:
    log_artifact = gate.artifacts[0]
    return (run_dir / log_artifact.path).read_text(encoding="utf-8")


def test_static_gate_normalizes_room_path_to_canonical_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_room(tmp_path, canonical)
    run_dir = tmp_path / "run"

    def fake_run_command(*args: Any, **kwargs: Any) -> CommandResult:
        evidence_workspace = kwargs.get("canonical_workspace") or kwargs["cwd"]
        return CommandResult(
            argv=("ruff",),
            display="python -m ruff check --no-cache .",
            exit_code=1,
            output=f"error at {evidence_workspace}/src/app.py\n",
            timed_out=False,
        )

    monkeypatch.setattr(gate_runner, "_run_command", fake_run_command)
    gate = gate_runner._gate_static_quality(
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    assert str(room) not in facts_json
    assert str(room) not in log_text
    assert str(canonical) in facts_json
    assert str(canonical) in log_text
    assert "src/app.py" in gate.facts["cited_files"]


def test_pytest_gate_normalizes_room_path_in_output_output_and_junit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_room(tmp_path, canonical)
    run_dir = tmp_path / "run"

    def fake_run_command(argv: list[str], **kwargs: Any) -> CommandResult:
        junit_path = Path(argv[argv.index("--junitxml") + 1])
        junit_path.write_text(
            '<testsuite tests="1" failures="1" errors="0" skipped="0">'
            '<testcase classname="tests.unit.test_app" name="test_fail">'
            f'<failure message="failed at {room}/src/app.py">'
            f"E   assert 1 == 2 at {room}/src/app.py\n"
            "</failure>"
            "</testcase>"
            "</testsuite>",
            encoding="utf-8",
        )
        evidence_workspace = kwargs.get("canonical_workspace") or kwargs["cwd"]
        return CommandResult(
            argv=tuple(argv),
            display="python -m pytest tests/unit -q",
            exit_code=1,
            output=f"FAILED tests/unit/test_app.py at {evidence_workspace}/src/app.py\n",
            timed_out=False,
        )

    monkeypatch.setattr(gate_runner, "_run_command", fake_run_command)
    gate = gate_runner._gate_pytest(
        gate_id="G4",
        name="unit_tests",
        target="tests/unit",
        require_contract=False,
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    junit_text = (run_dir / gate.facts["junit"]).read_text(encoding="utf-8")
    assert str(room) not in facts_json
    assert str(room) not in log_text
    assert str(room) not in junit_text
    assert str(canonical) in facts_json
    assert str(canonical) in log_text
    assert str(canonical) in junit_text
    assert gate.facts["parse_ok"] is True


def test_static_gate_normalizes_room_path_before_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_workspace_at(tmp_path / "run" / ".gate-rooms" / "G3" / "10.0.0.1" / "demo")
    run_dir = tmp_path / "run"
    raw_output = f"error at {room}/src/app.py\n"

    def fake_subprocess_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        return subprocess.CompletedProcess(argv, 1, raw_output, "")

    monkeypatch.setattr(gate_runner.subprocess, "run", fake_subprocess_run)
    gate = gate_runner._gate_static_quality(
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    assert str(room) not in facts_json
    assert str(room) not in log_text
    assert "10.0.0.1" not in facts_json
    assert "10.0.0.1" not in log_text
    assert str(canonical) in facts_json
    assert str(canonical) in log_text
    assert "src/app.py" in gate.facts["cited_files"]


def test_static_gate_normalizes_room_path_before_redaction_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_workspace_at(tmp_path / "run" / ".gate-rooms" / "G3" / "10.0.0.1" / "demo")
    run_dir = tmp_path / "run"
    raw_output = f"error at {room}/src/app.py\n"

    def fake_subprocess_run(argv: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(
            cmd=argv,
            timeout=kwargs["timeout"],
            output=raw_output,
            stderr="",
        )

    monkeypatch.setattr(gate_runner.subprocess, "run", fake_subprocess_run)
    gate = gate_runner._gate_static_quality(
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    assert all(item["timed_out"] for item in gate.facts["commands"])
    assert "command timed out after" in facts_json
    assert str(room) not in facts_json
    assert str(room) not in log_text
    assert "10.0.0.1" not in facts_json
    assert "10.0.0.1" not in log_text
    assert str(canonical) in facts_json
    assert str(canonical) in log_text


def test_static_gate_redacts_sensitive_canonical_path_after_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path, "workspace", "10.0.0.1", "demo")
    room = _make_workspace_at(tmp_path / "run" / ".gate-rooms" / "G3" / "demo")
    run_dir = tmp_path / "run"
    raw_output = f"error at {room}/src/app.py\n"

    def fake_subprocess_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        return subprocess.CompletedProcess(argv, 1, raw_output, "")

    monkeypatch.setattr(gate_runner.subprocess, "run", fake_subprocess_run)
    gate = gate_runner._gate_static_quality(
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    assert str(room) not in facts_json
    assert str(room) not in log_text
    assert "10.0.0.1" not in facts_json
    assert "10.0.0.1" not in log_text
    assert "[REDACTED]" in facts_json
    assert "[REDACTED]" in log_text


def test_pytest_gate_normalizes_xml_escaped_room_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_workspace_at(tmp_path / "run" / ".gate-rooms" / "G4" / "a&b" / "demo")
    run_dir = tmp_path / "run"
    escaped_room = xml_escape(str(room))
    junit_xml = (
        '<testsuite tests="1" failures="1" errors="0" skipped="0">'
        '<testcase classname="tests.unit.test_app" name="test_fail">'
        f'<failure message="failed at {escaped_room}/src/app.py">'
        f"E   assert 1 == 2 at {escaped_room}/src/app.py\n"
        "</failure>"
        "</testcase>"
        "</testsuite>"
    )

    def fake_subprocess_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        junit_path = Path(argv[argv.index("--junitxml") + 1])
        junit_path.write_text(junit_xml, encoding="utf-8")
        return subprocess.CompletedProcess(
            argv, 1, f"FAILED tests/unit/test_app.py at {room}/src/app.py\n", ""
        )

    monkeypatch.setattr(gate_runner.subprocess, "run", fake_subprocess_run)
    gate = gate_runner._gate_pytest(
        gate_id="G4",
        name="unit_tests",
        target="tests/unit",
        require_contract=False,
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    junit_text = (run_dir / gate.facts["junit"]).read_text(encoding="utf-8")
    assert str(room) not in facts_json
    assert "a&b" not in facts_json
    assert str(room) not in log_text
    assert "a&b" not in log_text
    assert "a&b" not in junit_text
    assert "a&amp;b" not in junit_text
    assert str(canonical) in facts_json
    assert str(canonical) in log_text
    assert str(canonical) in junit_text
    assert gate.facts["parse_ok"] is True


def test_pytest_gate_escapes_canonical_xml_special_path_in_passing_junit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path, "work&space", "demo")
    room = _make_workspace_at(tmp_path / "run" / ".gate-rooms" / "G4" / "demo")
    run_dir = tmp_path / "run"
    escaped_room = xml_escape(str(room))
    junit_xml = (
        '<testsuite tests="1" failures="0" errors="0" skipped="0">'
        f'<testcase classname="{escaped_room}/tests/unit" name="test_ok">'
        f"<system-out>ran at {escaped_room}/src/app.py</system-out>"
        "</testcase>"
        "</testsuite>"
    )

    def fake_subprocess_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        junit_path = Path(argv[argv.index("--junitxml") + 1])
        junit_path.write_text(junit_xml, encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, f"1 passed at {room}/src/app.py\n", "")

    monkeypatch.setattr(gate_runner.subprocess, "run", fake_subprocess_run)
    gate = gate_runner._gate_pytest(
        gate_id="G4",
        name="unit_tests",
        target="tests/unit",
        require_contract=False,
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    junit_text = (run_dir / gate.facts["junit"]).read_text(encoding="utf-8")
    assert gate.status == "pass"
    assert gate.facts["parse_ok"] is True
    assert str(room) not in facts_json
    assert str(room) not in log_text
    assert str(room) not in junit_text
    assert str(canonical) in facts_json
    assert str(canonical) in log_text
    assert "&amp;" in junit_text
    parsed = ET.fromstring(junit_text)
    testcase = parsed.find("testcase")
    assert testcase is not None
    assert testcase.attrib["classname"] == f"{canonical}/tests/unit"
    assert testcase.findtext("system-out") == f"ran at {canonical}/src/app.py"


def test_pytest_gate_preserves_malformed_junit_parse_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_workspace_at(tmp_path / "run" / ".gate-rooms" / "G4" / "demo")
    run_dir = tmp_path / "run"
    malformed_xml = f'<testsuite><testcase classname="{room}/src/app.py">'

    def fake_subprocess_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        junit_path = Path(argv[argv.index("--junitxml") + 1])
        junit_path.write_text(malformed_xml, encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "1 passed\n", "")

    monkeypatch.setattr(gate_runner.subprocess, "run", fake_subprocess_run)
    gate = gate_runner._gate_pytest(
        gate_id="G4",
        name="unit_tests",
        target="tests/unit",
        require_contract=False,
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    junit_text = (run_dir / gate.facts["junit"]).read_text(encoding="utf-8")
    assert gate.status == "fail"
    assert gate.facts["parse_ok"] is False
    assert str(room) not in junit_text
    assert str(canonical) in junit_text


def test_pytest_gate_rejects_originally_malformed_junit_repaired_by_path_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_workspace_at(tmp_path / "run" / ".gate-rooms" / "G4" / "a&b" / "demo")
    run_dir = tmp_path / "run"
    malformed_xml = (
        '<testsuite tests="1" failures="0" errors="0" skipped="0">'
        f'<testcase classname="{room}/tests/unit" name="test_ok">'
        f"<system-out>ran at {room}/src/app.py</system-out>"
        "</testcase>"
        "</testsuite>"
    )

    def fake_subprocess_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        junit_path = Path(argv[argv.index("--junitxml") + 1])
        junit_path.write_text(malformed_xml, encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, f"1 passed at {room}/src/app.py\n", "")

    monkeypatch.setattr(gate_runner.subprocess, "run", fake_subprocess_run)
    gate = gate_runner._gate_pytest(
        gate_id="G4",
        name="unit_tests",
        target="tests/unit",
        require_contract=False,
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    junit_text = (run_dir / gate.facts["junit"]).read_text(encoding="utf-8")
    assert gate.status == "fail"
    assert gate.facts["parse_ok"] is False
    assert gate.facts["tests"] == 0
    assert str(room) not in facts_json
    assert "a&b" not in facts_json
    assert str(room) not in log_text
    assert "a&b" not in log_text
    assert str(room) not in junit_text
    assert "a&b" not in junit_text
    assert str(canonical) in junit_text


def test_pytest_gate_handles_unknown_junit_encoding_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_workspace_at(tmp_path / "run" / ".gate-rooms" / "G4" / "demo")
    run_dir = tmp_path / "run"
    junit_xml = (
        '<?xml version="1.0" encoding="x-unknown"?>'
        '<testsuite tests="1" failures="0" errors="0" skipped="0">'
        f'<testcase classname="{room}/tests/unit" name="test_ok">'
        f"<system-out>ran at {room}/src/app.py</system-out>"
        "</testcase>"
        "</testsuite>"
    )

    def fake_subprocess_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        junit_path = Path(argv[argv.index("--junitxml") + 1])
        junit_path.write_text(junit_xml, encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, f"1 passed at {room}/src/app.py\n", "")

    monkeypatch.setattr(gate_runner.subprocess, "run", fake_subprocess_run)
    gate = gate_runner._gate_pytest(
        gate_id="G4",
        name="unit_tests",
        target="tests/unit",
        require_contract=False,
        workspace=room,
        canonical_workspace=canonical,
        run_dir=run_dir,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
        attempt=0,
    )

    facts_json = json.dumps(gate.facts)
    log_text = _read_log(run_dir, gate)
    junit_text = (run_dir / gate.facts["junit"]).read_text(encoding="utf-8")
    assert gate.status == "fail"
    assert gate.facts["parse_ok"] is False
    assert gate.facts["tests"] == 0
    assert str(room) not in facts_json
    assert str(room) not in log_text
    assert str(room) not in junit_text
    assert str(canonical) in junit_text
