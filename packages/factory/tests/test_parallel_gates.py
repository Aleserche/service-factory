from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.redaction import Redactor
from service_factory.gates import runner as gate_runner
from service_factory.gates.runner import CommandResult


def _make_canonical_workspace(tmp_path: Path) -> Path:
    canonical = tmp_path / "workspace" / "demo"
    (canonical / "src").mkdir(parents=True)
    (canonical / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (canonical / "tests" / "unit").mkdir(parents=True)
    return canonical


def _make_room(tmp_path: Path, canonical: Path) -> Path:
    room = tmp_path / "run" / ".gate-rooms" / "G4" / canonical.name
    (room / "src").mkdir(parents=True)
    (room / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (room / "tests" / "unit").mkdir(parents=True)
    return room


def test_static_gate_normalizes_room_path_to_canonical_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canonical = _make_canonical_workspace(tmp_path)
    room = _make_room(tmp_path, canonical)
    run_dir = tmp_path / "run"

    def fake_run_command(*args: Any, **kwargs: Any) -> CommandResult:
        return CommandResult(
            argv=("ruff",),
            display="python -m ruff check --no-cache .",
            exit_code=1,
            output=f"error at {room}/src/app.py\n",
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
    log_artifact = gate.artifacts[0]
    log_text = (run_dir / log_artifact.path).read_text(encoding="utf-8")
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
        return CommandResult(
            argv=tuple(argv),
            display="python -m pytest tests/unit -q",
            exit_code=1,
            output=f"FAILED tests/unit/test_app.py at {room}/src/app.py\n",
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
    log_artifact = gate.artifacts[0]
    log_text = (run_dir / log_artifact.path).read_text(encoding="utf-8")
    junit_bytes = (run_dir / gate.facts["junit"]).read_text(encoding="utf-8")
    assert str(room) not in facts_json
    assert str(room) not in log_text
    assert str(room) not in junit_bytes
    assert str(canonical) in facts_json
    assert str(canonical) in log_text
    assert str(canonical) in junit_bytes
    assert gate.facts["parse_ok"] is True
