from __future__ import annotations

import importlib
import json
import os
import sqlite3
import stat
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape as xml_escape

import pytest
from factory_harness.digests import sha256_bytes
from factory_harness.faults import InjectedCrash
from factory_harness.limits import LimitExceeded, LimitTracker, RunLimits, StageLimits
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.tools.policy import FileDigest
from service_factory.gates import isolation as gate_isolation
from service_factory.gates import runner as gate_runner
from service_factory.gates.evidence import GateEvidence
from service_factory.gates.identity import gate_input_digest
from service_factory.gates.runner import CommandResult
from service_factory.gates.source_manifest import GateSourceSnapshot, scan_gate_source

RUN_ID = "parallel-run"
GATE_IDS = ["G3", "G4", "G5"]
WAIT_SECONDS = 5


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
    room_only = room / "src" / "room_only.py"
    room_only.write_text("VALUE = 2\n", encoding="utf-8")
    raw_output = f"error at {room}/src/app.py\nerror at {room_only}\n"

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
    assert f"{canonical}/src/room_only.py" in log_text
    assert gate.facts["cited_files"] == ["src/app.py"]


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


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RunStore]:
    with RunStore(tmp_path / "state.sqlite3") as run_store:
        run_store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
        yield run_store


def _run_gates(
    workspace: Path,
    run_dir: Path,
    store: RunStore,
    *,
    limits: LimitTracker | None = None,
    **options: Any,
) -> list[GateEvidence]:
    if limits is None:
        limits = LimitTracker(RunLimits())
        limits.begin_stage("verifier_repair")
    return gate_runner.run_verifier_gates(
        workspace=workspace,
        run_dir=run_dir,
        store=store,
        run_id=RUN_ID,
        limits=limits,
        redactor=Redactor(),
        **options,
    )


def _row_ids(store: RunStore) -> list[str]:
    return [row["gate_id"] for row in store.list_gate_evidence(RUN_ID)]


def _reuse_digests(store: RunStore) -> list[str]:
    return [
        event["payload_digest"]
        for event in store.list_trace_events(RUN_ID)
        if event["event"] == "gate_reused"
    ]


def _canonical_digests(workspace: Path) -> list[str]:
    snapshot = scan_gate_source(workspace)
    environment = gate_runner._environment(workspace)
    return [
        gate_input_digest(
            workspace=workspace,
            gate_id=gate_id,
            gate_definition=definition,
            environment=environment,
            source_snapshot=snapshot,
        )
        for gate_id, definition in gate_runner._gate_definitions().items()
    ]


@dataclass(frozen=True)
class _GateCall:
    workspace: Path
    attempt: int
    input_digest: str


class _FakeGateRuntime:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: dict[str, list[_GateCall]] = {gate_id: [] for gate_id in GATE_IDS}
        self.failed: set[str] = set()
        self.before_return: Callable[[str, Path], None] | None = None
        monkeypatch.setattr(gate_runner, "_gate_static_quality", self.static_quality)
        monkeypatch.setattr(gate_runner, "_gate_pytest", self.pytest_gate)

    def counts(self) -> dict[str, int]:
        return {gate_id: len(calls) for gate_id, calls in self.calls.items()}

    def static_quality(self, **kwargs: Any) -> GateEvidence:
        return self._gate("G3", "static_quality", **kwargs)

    def pytest_gate(self, **kwargs: Any) -> GateEvidence:
        gate_id = kwargs.pop("gate_id")
        name = kwargs.pop("name")
        return self._gate(gate_id, name, **kwargs)

    def _gate(
        self,
        gate_id: str,
        name: str,
        *,
        workspace: Path,
        run_dir: Path,
        attempt: int,
        input_digest: str,
        **_: Any,
    ) -> GateEvidence:
        self.calls[gate_id].append(_GateCall(workspace, attempt, input_digest))
        status: Literal["pass", "fail"] = "fail" if gate_id in self.failed else "pass"
        exit_code = int(status == "fail")
        directory = run_dir / "evidence" / f"attempt-{attempt}"
        directory.mkdir(parents=True, exist_ok=True)
        artifact = directory / f"{gate_id}.{'log' if gate_id == 'G3' else 'xml'}"
        relative = artifact.relative_to(run_dir).as_posix()
        facts: dict[str, Any] = {"input_digest": input_digest}
        if gate_id == "G3":
            artifact.write_text(f"{gate_id} {status}\n", encoding="utf-8")
            facts["commands"] = [{"command": "fake check", "exit_code": exit_code}]
        else:
            failure = "<failure/>" if exit_code else ""
            artifact.write_text(
                f'<testsuite tests="1" failures="{exit_code}" errors="0" skipped="0">'
                f'<testcase name="test_http_kafka_contract">{failure}</testcase></testsuite>',
                encoding="utf-8",
            )
            facts.update(
                tests=1,
                passed=1 - exit_code,
                failed=exit_code,
                errors=0,
                skipped=0,
                parse_ok=True,
                junit=relative,
                http_tests=1,
                kafka_tests=1,
                contract_schema_tests=1,
            )
        gate = GateEvidence(
            gate_id=gate_id,
            name=name,
            status=status,
            required=True,
            started_at="2026-12-27T00:00:00Z",
            finished_at="2026-12-27T00:00:00Z",
            command=f"fake {gate_id}",
            exit_code=exit_code,
            facts=facts,
            artifacts=[FileDigest(path=relative, sha256=sha256_bytes(artifact.read_bytes()))],
        )
        if self.before_return is not None:
            self.before_return(gate_id, workspace)
        return gate


def test_parallel_gates_record_spans_and_expose_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    fake = _FakeGateRuntime(monkeypatch)

    def pause_before_return(gate_id: str, _room: Path) -> None:
        del gate_id
        time.sleep(0.04)

    fake.before_return = pause_before_return
    gates = _run_gates(workspace, run_dir, store)
    assert [gate.gate_id for gate in gates] == GATE_IDS

    spans = store.list_operation_spans(RUN_ID)
    gate_spans = [span for span in spans if span["operation"] == "gate"]
    group_spans = [span for span in spans if span["operation"] == "gate_group"]
    assert {span["name"] for span in gate_spans} == set(GATE_IDS)
    assert all(span["stage"] == "verifier_repair" for span in gate_spans)
    assert all(span["duration_ms"] is not None for span in gate_spans)
    groups = {span["parallel_group"] for span in gate_spans}
    assert len(groups) == 1
    group_key = next(iter(groups))
    assert isinstance(group_key, str) and group_key.startswith("verifier-attempt-0-g")
    assert len(group_spans) == 1
    assert group_spans[0]["parallel_group"] == group_key
    assert group_spans[0]["duration_ms"] is not None
    gate_total = sum(int(span["duration_ms"]) for span in gate_spans)
    assert gate_total > int(group_spans[0]["duration_ms"])


def test_repeated_gate_executions_use_distinct_parallel_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    _FakeGateRuntime(monkeypatch)
    _run_gates(workspace, run_dir, store)
    (workspace / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    _run_gates(workspace, run_dir, store)
    spans = store.list_operation_spans(RUN_ID)
    group_keys = {span["parallel_group"] for span in spans if span["operation"] == "gate_group"}
    gate_keys = {span["parallel_group"] for span in spans if span["operation"] == "gate"}
    assert len(group_keys) == 2
    assert gate_keys == group_keys


def test_parallel_gates_overlap_and_finalize_in_gate_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    fake = _FakeGateRuntime(monkeypatch)
    barrier = threading.Barrier(3, timeout=WAIT_SECONDS)
    g5_done, g4_done = threading.Event(), threading.Event()
    completions: list[str] = []

    def wait_for_later_gate(gate_id: str, _room: Path) -> None:
        barrier.wait()
        if gate_id == "G4":
            assert g5_done.wait(WAIT_SECONDS)
        if gate_id == "G3":
            assert g4_done.wait(WAIT_SECONDS)

    class ObservedExecutor(ThreadPoolExecutor):
        def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
            gate_id = args[0]
            future = super().submit(fn, *args, **kwargs)

            def record_completion(_future: Future[Any]) -> None:
                completions.append(gate_id)
                if gate_id == "G5":
                    g5_done.set()
                if gate_id == "G4":
                    g4_done.set()

            future.add_done_callback(record_completion)
            return future

    fake.before_return = wait_for_later_gate
    monkeypatch.setattr(gate_runner, "ThreadPoolExecutor", ObservedExecutor)
    gates = _run_gates(workspace, run_dir, store)

    assert completions == ["G5", "G4", "G3"]
    assert [gate.gate_id for gate in gates] == GATE_IDS
    assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
    assert _row_ids(store) == GATE_IDS
    for gate_id in GATE_IDS:
        assert (run_dir / "evidence" / "attempt-0" / f"{gate_id}.json").is_file()


@pytest.mark.parametrize(
    "stale_mode",
    [0o700, 0o000] if hasattr(os, "O_PATH") and Path("/proc/self/fd").is_dir() else [0o700],
    ids=lambda mode: f"mode-{mode:03o}",
)
def test_parallel_gates_use_distinct_isolated_rooms_and_clean_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore, stale_mode: int
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    run_dir = tmp_path / "run"
    rooms_root = run_dir / ".gate-rooms"
    stale = rooms_root / "stale"
    stale.mkdir(parents=True)
    (stale / "old.txt").write_text("stale", encoding="utf-8")
    (stale / "outside-link").symlink_to(workspace, target_is_directory=True)
    stale.chmod(stale_mode)
    rooms_root.chmod(stale_mode)
    fake = _FakeGateRuntime(monkeypatch)
    barrier = threading.Barrier(3, timeout=WAIT_SECONDS)

    def mutate_room(gate_id: str, room: Path) -> None:
        assert room == rooms_root / gate_id / workspace.name
        assert not stale.exists()
        assert scan_gate_source(room) == snapshot
        barrier.wait()
        (room / "src" / "app.py").write_text(gate_id, encoding="utf-8")
        (room / "link.py").symlink_to(workspace / "src" / "app.py")

    fake.before_return = mutate_room
    _run_gates(workspace, run_dir, store)

    rooms = {calls[0].workspace for calls in fake.calls.values()}
    assert len(rooms) == 3 and workspace not in rooms
    assert scan_gate_source(workspace) == snapshot
    assert not rooms_root.exists()


def test_parallel_gates_persist_earlier_gates_while_later_gate_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    fake = _FakeGateRuntime(monkeypatch)
    g5_started, release_g5 = threading.Event(), threading.Event()

    def block_g5(gate_id: str, _room: Path) -> None:
        if gate_id == "G3":
            assert g5_started.wait(WAIT_SECONDS)
        if gate_id == "G5":
            g5_started.set()
            assert release_g5.wait(WAIT_SECONDS)

    fake.before_return = block_g5
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(_run_gates, workspace, run_dir, store)
        try:
            assert g5_started.wait(WAIT_SECONDS)
            with closing(sqlite3.connect(f"{store.path.as_uri()}?mode=ro", uri=True)) as reader:
                deadline = time.monotonic() + WAIT_SECONDS
                while True:
                    rows = reader.execute(
                        "SELECT gate_id FROM gate_evidence WHERE run_id = ? ORDER BY id",
                        (RUN_ID,),
                    ).fetchall()
                    if rows == [("G3",), ("G4",)] or time.monotonic() >= deadline:
                        break
                    time.sleep(0.01)
                assert rows == [("G3",), ("G4",)]
            assert not result.done()
            for gate_id in ("G3", "G4"):
                assert (run_dir / "evidence" / "attempt-0" / f"{gate_id}.json").is_file()
            assert not (run_dir / "evidence" / "attempt-0" / "G5.json").exists()
        finally:
            release_g5.set()
        result.result(timeout=WAIT_SECONDS)

    assert _row_ids(store) == GATE_IDS
    assert not (run_dir / ".gate-rooms").exists()


def test_parallel_gates_keep_earlier_gates_and_wait_for_workers_on_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    fake = _FakeGateRuntime(monkeypatch)
    g5_started, g4_crashing, release_g5 = threading.Event(), threading.Event(), threading.Event()
    g5_room_intact = threading.Event()
    crash = InjectedCrash()

    def crash_g4_and_block_g5(gate_id: str, room: Path) -> None:
        if gate_id == "G4":
            assert g5_started.wait(WAIT_SECONDS)
            g4_crashing.set()
            raise crash
        if gate_id == "G5":
            g5_started.set()
            assert release_g5.wait(WAIT_SECONDS)
            if (room / "src" / "app.py").is_file():
                g5_room_intact.set()

    fake.before_return = crash_g4_and_block_g5
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(_run_gates, workspace, run_dir, store)
        try:
            assert g4_crashing.wait(WAIT_SECONDS)
            assert g5_started.wait(WAIT_SECONDS)
            with pytest.raises(TimeoutError):
                result.result(timeout=0.1)
            assert fake.calls["G5"][0].workspace.is_dir()
        finally:
            release_g5.set()
        with pytest.raises(InjectedCrash) as raised:
            result.result(timeout=WAIT_SECONDS)
        assert raised.value is crash

    assert _row_ids(store) == ["G3"]
    assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
    assert g5_room_intact.is_set()
    assert not (run_dir / "evidence" / "attempt-0" / "G5.json").exists()
    assert not (run_dir / ".gate-rooms").exists()
    assert _reuse_digests(store) == []

    fake.before_return = None
    gates = _run_gates(workspace, run_dir, store)
    assert fake.counts() == {"G3": 1, "G4": 2, "G5": 2}
    assert _row_ids(store) == GATE_IDS
    assert _reuse_digests(store) == [gates[0].facts["input_digest"]]


@pytest.mark.parametrize("parallel_first", [False, True])
def test_parallel_and_serial_reuse_interoperate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore, parallel_first: bool
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    fake = _FakeGateRuntime(monkeypatch)
    first = _run_gates(workspace, run_dir, store, parallel_gates=parallel_first)
    rows = store.list_gate_evidence(RUN_ID)
    second = _run_gates(workspace, run_dir, store, parallel_gates=not parallel_first, attempt=1)

    assert first == second
    assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
    assert store.list_gate_evidence(RUN_ID) == rows
    expected_digests = _canonical_digests(workspace)
    assert [gate.facts["input_digest"] for gate in first] == expected_digests
    assert [fake.calls[gate_id][0].input_digest for gate_id in GATE_IDS] == expected_digests
    assert _reuse_digests(store) == expected_digests
    assert not (run_dir / "evidence" / "attempt-1").exists()
    assert not (run_dir / ".gate-rooms").exists()


def test_parallel_gates_fall_back_to_serial_when_room_preparation_fails_with_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    rooms_root = run_dir / ".gate-rooms"
    fake = _FakeGateRuntime(monkeypatch)
    fake.failed.update(("G4", "G5"))
    first = _run_gates(workspace, run_dir, store, parallel_gates=False)
    fake.failed.clear()
    prepare = gate_isolation.GateRooms.prepare
    attempted: list[str] = []

    def fail_second_room(
        rooms: gate_isolation.GateRooms, source: Path, snapshot: GateSourceSnapshot, room: Path
    ) -> bool:
        gate_id = room.parent.name
        attempted.append(gate_id)
        if gate_id == "G5":
            assert (rooms_root / "G4" / workspace.name).is_dir()
            return False
        return prepare(rooms, source, snapshot, room)

    def check_cleanup(_gate_id: str, room: Path) -> None:
        assert room == workspace
        assert not rooms_root.exists()

    monkeypatch.setattr(gate_isolation.GateRooms, "prepare", fail_second_room)
    fake.before_return = check_cleanup
    second = _run_gates(workspace, run_dir, store, attempt=1)

    assert attempted == ["G4", "G5"]
    assert second[0] == first[0]
    assert [gate.status for gate in second] == ["pass", "pass", "pass"]
    assert [gate.facts["input_digest"] for gate in second] == _canonical_digests(workspace)
    assert fake.counts() == {"G3": 1, "G4": 2, "G5": 2}
    assert all(fake.calls[gate_id][-1].attempt == 1 for gate_id in ("G4", "G5"))
    assert _row_ids(store) == ["G3", "G4", "G5", "G4", "G5"]
    assert _reuse_digests(store) == [first[0].facts["input_digest"]]
    assert not rooms_root.exists()


def test_parallel_gates_fall_back_to_serial_for_symlinked_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    (workspace / "link.py").symlink_to(workspace / "src" / "app.py")
    run_dir = tmp_path / "run"
    rooms_root = run_dir / ".gate-rooms"
    _make_workspace_at(rooms_root / "G3" / workspace.name)
    fake = _FakeGateRuntime(monkeypatch)

    def check_workspace(_gate_id: str, cwd: Path) -> None:
        assert cwd == workspace
        assert not rooms_root.exists()

    fake.before_return = check_workspace
    fallback = _run_gates(workspace, run_dir, store)
    serial = _run_gates(workspace, run_dir, store, parallel_gates=False)

    assert fallback == serial
    assert [gate.gate_id for gate in fallback] == GATE_IDS
    assert _row_ids(store) == GATE_IDS + GATE_IDS
    assert fake.counts() == {"G3": 2, "G4": 2, "G5": 2}
    assert _reuse_digests(store) == []
    assert not rooms_root.exists()


@pytest.mark.parametrize("replacement", ["ancestor", "rooms-root"])
def test_parallel_gates_cleanup_preserves_replacement_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore, replacement: str
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    runs_dir = tmp_path / "runs"
    run_dir = runs_dir / "run"
    rooms_root = run_dir / ".gate-rooms"
    replaced_path = runs_dir if replacement == "ancestor" else rooms_root
    detached = tmp_path / "detached"
    outside = tmp_path / "replacement"
    relative_root = rooms_root.relative_to(replaced_path)
    outside_root = outside / relative_root
    outside_gate = outside_root / "G3"
    outside_gate.mkdir(parents=True)
    sentinel = outside_gate / "sentinel"
    sentinel.write_text("keep", encoding="utf-8")
    outside_root.chmod(0o750)
    outside_gate.chmod(0o550)
    sentinel.chmod(0o640)
    fake = _FakeGateRuntime(monkeypatch)
    scan = gate_isolation._scan_fd
    workspace_stat = workspace.stat()

    def replace_during_verification(fd: int) -> GateSourceSnapshot:
        if not detached.exists() and os.path.samestat(os.fstat(fd), workspace_stat):
            replaced_path.rename(detached)
            if replacement == "ancestor":
                replaced_path.symlink_to(outside, target_is_directory=True)
            else:
                outside.rename(replaced_path)
        return scan(fd)

    monkeypatch.setattr(gate_isolation, "_scan_fd", replace_during_verification)
    _run_gates(workspace, run_dir, store)

    assert (rooms_root / "G3" / "sentinel").read_text(encoding="utf-8") == "keep"
    assert [path.name for path in rooms_root.iterdir()] == ["G3"]
    assert [path.name for path in (rooms_root / "G3").iterdir()] == ["sentinel"]
    assert stat.S_IMODE(rooms_root.stat().st_mode) == 0o750
    assert stat.S_IMODE((rooms_root / "G3").stat().st_mode) == 0o550
    assert stat.S_IMODE((rooms_root / "G3" / "sentinel").stat().st_mode) == 0o640
    detached_root = detached / relative_root
    assert not (detached_root / "G3").exists()
    assert detached_root.exists() == (replacement == "rooms-root")
    assert all([call.workspace for call in calls] == [workspace] for calls in fake.calls.values())
    assert _row_ids(store) == GATE_IDS
    assert _reuse_digests(store) == []


@pytest.mark.parametrize("missing_flag", ["O_DIRECTORY", "O_NOFOLLOW"])
def test_missing_room_flags_allow_import_and_serial_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore, missing_flag: str
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    stale_room = _make_workspace_at(run_dir / ".gate-rooms" / "G3" / workspace.name)
    fake = _FakeGateRuntime(monkeypatch)

    try:
        with monkeypatch.context() as platform:
            platform.delattr(os, missing_flag, raising=False)
            importlib.reload(gate_isolation)
        assert [gate.gate_id for gate in _run_gates(workspace, run_dir, store)] == GATE_IDS
    finally:
        importlib.reload(gate_isolation)

    assert (stale_room / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert all([call.workspace for call in calls] == [workspace] for calls in fake.calls.values())
    assert _row_ids(store) == GATE_IDS
    assert _reuse_digests(store) == []


def test_parallel_gates_wall_clock_exhausted_raises_before_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    run_dir = tmp_path / "run"
    now = 0.0
    limits = LimitTracker(
        RunLimits(max_wall_clock_s=1, stages={"verifier_repair": StageLimits(max_wall_clock_s=1)}),
        clock=lambda: now,
    )
    limits.begin_stage("verifier_repair")
    now = 2.0
    commands: list[str] = []

    def record_command(*_args: Any, **kwargs: Any) -> CommandResult:
        commands.append(kwargs["display"])
        raise AssertionError("no command should run after the deadline")

    monkeypatch.setattr(gate_runner, "_run_command", record_command)
    with pytest.raises(LimitExceeded, match="wall-clock"):
        _run_gates(workspace, run_dir, store, limits=limits, parallel_gates=True)
    assert commands == []
    assert _row_ids(store) == []
    assert not (run_dir / ".gate-rooms").exists()


def test_parallel_gate_failure_evidence_matches_serial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RunStore
) -> None:
    workspace = _make_canonical_workspace(tmp_path)
    serial_dir, parallel_dir = tmp_path / "serial", tmp_path / "parallel"

    executed_in: set[Path] = set()

    def fail_command(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cwd = kwargs["cwd"]
        executed_in.add(cwd)
        if "--junitxml" in argv:
            junit = Path(argv[argv.index("--junitxml") + 1])
            junit.write_text(
                '<testsuite tests="1" failures="1" errors="0" skipped="0">'
                '<testcase classname="tests.test_app" name="test_fail">'
                f'<failure message="failed at {cwd}/src/app.py">'
                f"E   assert 1 == 2 at {cwd}/src/app.py\n"
                "</failure></testcase></testsuite>",
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(argv, 1, f"failure at {cwd}/src/app.py\n", "")

    monkeypatch.setattr(gate_runner.subprocess, "run", fail_command)
    serial = _run_gates(workspace, serial_dir, store, parallel_gates=False)
    with RunStore(tmp_path / "parallel.sqlite3") as parallel_store:
        parallel_store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
        parallel = _run_gates(workspace, parallel_dir, parallel_store)

    assert executed_in == {workspace} | {
        parallel_dir / ".gate-rooms" / gate_id / workspace.name for gate_id in GATE_IDS
    }
    for serial_gate, parallel_gate in zip(serial, parallel, strict=True):
        assert serial_gate.status == parallel_gate.status == "fail"
        assert serial_gate.facts["diagnostics"] == parallel_gate.facts["diagnostics"]
        assert parallel_gate.facts["diagnostics"]
        assert (
            serial_gate.facts["cited_files"] == parallel_gate.facts["cited_files"] == ["src/app.py"]
        )
        assert serial_gate.command == parallel_gate.command
        assert serial_gate.exit_code == parallel_gate.exit_code == 1
        assert serial_gate.facts.get("commands") == parallel_gate.facts.get("commands")
        assert ".gate-rooms" not in json.dumps(parallel_gate.facts)
    for evidence_file in (parallel_dir / "evidence" / "attempt-0").iterdir():
        assert ".gate-rooms" not in evidence_file.read_text(encoding="utf-8")
