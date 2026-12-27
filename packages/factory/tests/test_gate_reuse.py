from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from build_helpers import (
    PINGPONG_DIR,
    StaticReleaseTarget,
    approve,
    clean_factory_env,
    connect,
    resume,
    rows,
    run_row,
    start_paused_run,
)
from factory_harness.digests import canonical_json, sha256_bytes
from factory_harness.faults import InjectedCrash
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import ScriptedAdapter
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.tools import WorkspacePolicy
from factory_harness.tools.policy import FileDigest
from service_factory.gates import identity as identity_module
from service_factory.gates import runner as gate_runner
from service_factory.gates import source_manifest as source_manifest_module
from service_factory.gates.evidence import GateEvidence
from service_factory.gates.identity import gate_input_digest
from service_factory.gates.reporter import gate_evidence_is_valid
from service_factory.gates.reuse import find_reusable_gate
from service_factory.gates.runner import run_verifier_gates
from service_factory.gates.source_manifest import (
    canonical_source_manifest,
    is_volatile_source_path,
    scan_gate_source,
)
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.pipeline import build as build_module
from service_factory.pipeline import resume as resume_module
from service_factory.pipeline.configs import load_stage_configs
from service_factory.spec.deterministic import run_deterministic_validation

RUN_ID = "run-1"


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)
    for key in ("DOCKER_HOST", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
        monkeypatch.delenv(key, raising=False)


def _make_workspace(root: Path) -> Path:
    workspace = root / "workspace"
    (workspace / "src").mkdir(parents=True)
    (workspace / "tests" / "unit").mkdir(parents=True)
    (workspace / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (workspace / "tests" / "unit" / "test_app.py").write_text(
        "def test_app():\n    assert True\n", encoding="utf-8"
    )
    return workspace


def _make_store(root: Path) -> RunStore:
    root.mkdir(parents=True, exist_ok=True)
    store = RunStore(root / "state.sqlite3")
    store.create_run(RUN_ID, "pingpong", "scripted", "0.1.0")
    return store


def _limits(max_repair_attempts: int = 1) -> LimitTracker:
    limits = LimitTracker(RunLimits(max_repair_attempts=max_repair_attempts))
    limits.begin_stage("verifier_repair")
    return limits


def _run_gates(
    workspace: Path,
    run_dir: Path,
    store: RunStore,
    *,
    attempt: int = 0,
) -> list[GateEvidence]:
    return run_verifier_gates(
        workspace=workspace,
        run_dir=run_dir,
        store=store,
        run_id=RUN_ID,
        limits=_limits(),
        redactor=Redactor(),
        attempt=attempt,
    )


def _build_gate_evidence(
    *,
    gate_id: str,
    name: str,
    run_dir: Path,
    attempt: int,
    input_digest: str,
    status: Literal["pass", "fail"] = "pass",
) -> GateEvidence:
    evidence_dir = run_dir / "evidence" / f"attempt-{attempt}"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    artifact_rel = f"evidence/attempt-{attempt}/{gate_id}-fake.log"
    artifact_path = run_dir / artifact_rel
    artifact_path.write_text(f"{gate_id} {status} {input_digest}\n", encoding="utf-8")
    passed = status == "pass"
    facts: dict[str, Any] = {}
    if gate_id == "G3":
        facts["commands"] = [
            {
                "command": f"fake {gate_id}",
                "exit_code": 0 if passed else 1,
                "timed_out": False,
            }
        ]
    else:
        facts.update(
            {
                "tests": 1,
                "passed": 1 if passed else 0,
                "failed": 0 if passed else 1,
                "errors": 0,
                "skipped": 0,
                "parse_ok": True,
                "junit": artifact_rel,
            }
        )
        if gate_id == "G5":
            facts.update(
                {
                    "http_tests": 1,
                    "kafka_tests": 1,
                    "contract_schema_tests": 1,
                }
            )
        if not passed:
            facts["diagnostics"] = [
                {"test": "tests/unit/test_app.py::test_app", "detail": "AssertionError: boom"}
            ]
    facts["input_digest"] = input_digest
    return GateEvidence(
        gate_id=gate_id,
        name=name,
        status=status,
        required=True,
        started_at="2026-12-27T00:00:00Z",
        finished_at="2026-12-27T00:00:00Z",
        command=f"fake {gate_id}",
        exit_code=0 if passed else 1,
        facts=facts,
        artifacts=[FileDigest(path=artifact_rel, sha256=sha256_bytes(artifact_path.read_bytes()))],
    )


class _FakeGateRuntime:
    """Deterministic G3-G5 builders that write real artifacts under the run dir."""

    def __init__(
        self,
        run_dir: Path,
        *,
        statuses: dict[str, Literal["pass", "fail"]] | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.statuses = dict(statuses or {})
        self.calls: dict[str, list[dict[str, Any]]] = {"G3": [], "G4": [], "G5": []}
        self.crash_gates: set[str] = set()
        self.g5_started = threading.Event()

    def counts(self) -> dict[str, int]:
        return {gate_id: len(calls) for gate_id, calls in self.calls.items()}

    def static_quality(
        self,
        *,
        workspace: Path,
        run_dir: Path,
        limits: Any,
        redactor: Any,
        attempt: int,
        input_digest: str,
        **_: Any,
    ) -> GateEvidence:
        del workspace, limits, redactor
        self.calls["G3"].append({"attempt": attempt, "input_digest": input_digest})
        if "G3" in self.crash_gates:
            raise InjectedCrash()
        return _build_gate_evidence(
            gate_id="G3",
            name="static_quality",
            run_dir=run_dir,
            attempt=attempt,
            input_digest=input_digest,
            status=self.statuses.get("G3", "pass"),
        )

    def pytest_gate(
        self,
        *,
        gate_id: str,
        name: str,
        target: str,
        require_contract: bool,
        workspace: Path,
        run_dir: Path,
        limits: Any,
        redactor: Any,
        attempt: int,
        input_digest: str,
        **_: Any,
    ) -> GateEvidence:
        del target, require_contract, workspace, limits, redactor
        self.calls[gate_id].append(
            {
                "attempt": attempt,
                "name": name,
                "input_digest": input_digest,
            }
        )
        if gate_id == "G5":
            self.g5_started.set()
        if gate_id in self.crash_gates:
            if gate_id == "G4":
                assert self.g5_started.wait(timeout=5)
            raise InjectedCrash()
        return _build_gate_evidence(
            gate_id=gate_id,
            name=name,
            run_dir=run_dir,
            attempt=attempt,
            input_digest=input_digest,
            status=self.statuses.get(gate_id, "pass"),
        )

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(gate_runner, "_gate_static_quality", self.static_quality)
        monkeypatch.setattr(gate_runner, "_gate_pytest", self.pytest_gate)


def _setup_case(
    tmp_path: Path,
    label: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    statuses: dict[str, Literal["pass", "fail"]] | None = None,
) -> tuple[Path, Path, RunStore, _FakeGateRuntime]:
    root = tmp_path / label
    workspace = _make_workspace(root)
    run_dir = root / "run"
    run_dir.mkdir(parents=True)
    store = _make_store(root)
    fake = _FakeGateRuntime(run_dir, statuses=statuses)
    fake.install(monkeypatch)
    return workspace, run_dir, store, fake


def test_gate_input_digest_changes_with_workspace_and_gate_inputs(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    definition = {
        "gate_id": "G4",
        "name": "unit_tests",
        "target": "tests/unit",
        "require_contract": False,
    }
    environment = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
        "PYTHONPATH": str(workspace / "src"),
    }
    first = gate_input_digest(
        workspace=workspace,
        gate_id="G4",
        gate_definition=definition,
        environment=environment,
    )
    assert first.startswith("sha256:")
    assert len(first) == len("sha256:") + 64
    assert (
        gate_input_digest(
            workspace=workspace,
            gate_id="G4",
            gate_definition=definition,
            environment=environment,
        )
        == first
    )

    source = workspace / "src" / "app.py"
    os.utime(source, (1_700_000_000, 1_700_000_000))
    assert (
        gate_input_digest(
            workspace=workspace,
            gate_id="G4",
            gate_definition=definition,
            environment=environment,
        )
        == first
    )

    volatile = workspace / "__pycache__" / "app.cpython-314.pyc"
    volatile.parent.mkdir(parents=True, exist_ok=True)
    volatile.write_bytes(b"cache")
    (workspace / ".coverage").write_text("coverage", encoding="utf-8")
    (workspace / ".factory").mkdir(exist_ok=True)
    (workspace / ".factory" / "state.json").write_text("{}", encoding="utf-8")
    assert (
        gate_input_digest(
            workspace=workspace,
            gate_id="G4",
            gate_definition=definition,
            environment=environment,
        )
        == first
    )

    manifest = canonical_source_manifest(workspace)
    assert "src/app.py" in manifest
    assert "__pycache__/app.cpython-314.pyc" not in manifest
    assert ".coverage" not in manifest
    assert ".factory/state.json" not in manifest
    assert is_volatile_source_path("__pycache__/app.cpython-314.pyc") is True
    assert is_volatile_source_path(".factory/render_attribution.json") is True
    assert is_volatile_source_path("src/app.py") is False

    source.write_text("VALUE = 2\n", encoding="utf-8")
    changed_source = gate_input_digest(
        workspace=workspace,
        gate_id="G4",
        gate_definition=definition,
        environment=environment,
    )
    assert changed_source != first

    changed_environment = gate_input_digest(
        workspace=workspace,
        gate_id="G4",
        gate_definition=definition,
        environment={**environment, "DOCKER_HOST": "tcp://127.0.0.1:2375"},
    )
    assert changed_environment != changed_source

    changed_definition = gate_input_digest(
        workspace=workspace,
        gate_id="G4",
        gate_definition={**definition, "require_contract": True},
        environment=environment,
    )
    assert changed_definition not in {first, changed_source, changed_environment}

    original_version = identity_module.importlib.metadata.version

    def fake_version(name: str) -> str:
        if name == "ruff":
            return "999.0.0"
        return original_version(name)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(identity_module.importlib.metadata, "version", fake_version)
        changed_runtime = gate_input_digest(
            workspace=workspace,
            gate_id="G4",
            gate_definition=definition,
            environment=environment,
        )
    assert changed_runtime != changed_source


def test_run_verifier_gates_reuses_only_latest_valid_pass_for_same_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Same inputs: reuse stored objects, call no gate, trace reuse, insert no rows.
    workspace, run_dir, store, fake = _setup_case(tmp_path, "same-inputs", monkeypatch)
    try:
        first = _run_gates(workspace, run_dir, store)
        assert [gate.gate_id for gate in first] == ["G3", "G4", "G5"]
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
        initial_rows = store.list_gate_evidence(RUN_ID)
        assert [row["gate_id"] for row in initial_rows] == ["G3", "G4", "G5"]
        assert len(initial_rows) == 3

        # Changing only evidence timestamps does not invalidate reuse.
        with closing(sqlite3.connect(run_dir.parent / "state.sqlite3")) as connection:
            connection.execute(
                "UPDATE gate_evidence SET started_at = ?, finished_at = ?",
                ("2026-12-27T01:02:03Z", "2026-12-27T01:02:04Z"),
            )
            connection.commit()
        stored_rows = store.list_gate_evidence(RUN_ID)

        second = _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
        assert len(second) == 3
        assert [gate.gate_id for gate in second] == ["G3", "G4", "G5"]
        assert all(gate.status == "pass" for gate in second)
        assert all(gate.started_at == "2026-12-27T01:02:03Z" for gate in second)
        assert store.list_gate_evidence(RUN_ID) == stored_rows
        for gate in second:
            row = next(item for item in stored_rows if item["gate_id"] == gate.gate_id)
            assert gate.facts == json.loads(row["facts_json"])
            assert [artifact.model_dump(mode="json") for artifact in gate.artifacts] == (
                json.loads(row["artifacts_json"])
            )
        reuse_events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
        assert len(reuse_events) == 3
        assert {event["stage"] for event in reuse_events} == {"verifier_repair"}
        assert {event["status"] for event in reuse_events} == {"pass"}
        assert {event["attempt"] for event in reuse_events} == {1}
        assert {event["payload_digest"] for event in reuse_events} == {
            gate.facts["input_digest"] for gate in first
        }
    finally:
        store.close()

    # Editing a workspace source file changes the digest and reruns every gate.
    workspace, run_dir, store, fake = _setup_case(tmp_path, "workspace-edit", monkeypatch)
    try:
        first = _run_gates(workspace, run_dir, store)
        first_digests = {gate.gate_id: gate.facts["input_digest"] for gate in first}
        (workspace / "src" / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
        second = _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 2, "G4": 2, "G5": 2}
        for gate in second:
            assert gate.facts["input_digest"] != first_digests[gate.gate_id]
        assert len(store.list_gate_evidence(RUN_ID)) == 6
    finally:
        store.close()

    # Changing the gate environment changes the digest and reruns.
    workspace, run_dir, store, fake = _setup_case(tmp_path, "environment-change", monkeypatch)
    try:
        first = _run_gates(workspace, run_dir, store)
        first_digests = {gate.gate_id: gate.facts["input_digest"] for gate in first}
        monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:2375")
        second = _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 2, "G4": 2, "G5": 2}
        for gate in second:
            assert gate.facts["input_digest"] != first_digests[gate.gate_id]
    finally:
        store.close()

    # A latest fail row is rerun even when an older pass has the same digest.
    workspace, run_dir, store, fake = _setup_case(tmp_path, "latest-fail", monkeypatch)
    try:
        first = _run_gates(workspace, run_dir, store)
        g4_row = next(row for row in store.list_gate_evidence(RUN_ID) if row["gate_id"] == "G4")
        g4_facts = json.loads(g4_row["facts_json"])
        store.record_gate_evidence(
            RUN_ID,
            gate_id="G4",
            name="unit_tests",
            status="fail",
            required=True,
            started_at="2026-12-27T00:00:02Z",
            finished_at="2026-12-27T00:00:02Z",
            command="fake G4",
            exit_code=1,
            facts=g4_facts,
            artifacts=json.loads(g4_row["artifacts_json"]),
        )
        second = _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 2, "G5": 1}
        assert [gate.status for gate in second] == ["pass", "pass", "pass"]
        events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
        assert {event["payload_digest"] for event in events} == {
            first[0].facts["input_digest"],
            first[2].facts["input_digest"],
        }
        assert len(store.list_gate_evidence(RUN_ID)) == 5
    finally:
        store.close()

    # A latest row without input_digest is rerun (legacy row).
    workspace, run_dir, store, fake = _setup_case(tmp_path, "missing-digest", monkeypatch)
    try:
        _run_gates(workspace, run_dir, store)
        g3_row = next(row for row in store.list_gate_evidence(RUN_ID) if row["gate_id"] == "G3")
        g3_facts = json.loads(g3_row["facts_json"])
        g3_facts.pop("input_digest")
        store.record_gate_evidence(
            RUN_ID,
            gate_id="G3",
            name="static_quality",
            status="pass",
            required=True,
            started_at="2026-12-27T00:00:02Z",
            finished_at="2026-12-27T00:00:02Z",
            command="fake G3",
            exit_code=0,
            facts=g3_facts,
            artifacts=json.loads(g3_row["artifacts_json"]),
        )
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 2, "G4": 1, "G5": 1}
        assert len(store.list_gate_evidence(RUN_ID)) == 5
    finally:
        store.close()

    # Deleting or changing a referenced artifact reruns only that gate.
    workspace, run_dir, store, fake = _setup_case(tmp_path, "artifact-integrity", monkeypatch)
    try:
        _run_gates(workspace, run_dir, store)
        g4_artifact = run_dir / "evidence" / "attempt-0" / "G4-fake.log"
        g4_artifact.unlink()
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 2, "G5": 1}
        assert len(store.list_gate_evidence(RUN_ID)) == 4

        g5_artifact = run_dir / "evidence" / "attempt-0" / "G5-fake.log"
        g5_artifact.write_bytes(b"tampered evidence\n")
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 2, "G5": 2}
        assert len(store.list_gate_evidence(RUN_ID)) == 5
    finally:
        store.close()


@pytest.mark.parametrize(
    "relative",
    ["tests/unit/helper.sh", "tests/unit/fixtures/report.json", "tests/unit/build/input.txt"],
)
def test_gate_reuse_invalidated_by_fixture_edits_and_permission_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "changed-input", monkeypatch)
    source = workspace / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("original\n", encoding="utf-8")
    source.chmod(0o755)
    with store:
        before = _run_gates(workspace, run_dir, store)
        if source.suffix == ".sh":
            source.chmod(0o644)
        else:
            source.write_text("changed\n", encoding="utf-8")
        after = _run_gates(workspace, run_dir, store, attempt=1)
        assert after[1].facts["input_digest"] != before[1].facts["input_digest"]
        assert fake.counts()["G4"] == 2


def test_gate_reuse_never_reads_or_reuses_a_symlinked_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "linked-root", monkeypatch)
    with store:
        before = _run_gates(workspace, run_dir, store)
        relocated = workspace.rename(tmp_path / "relocated")
        workspace.symlink_to(relocated, target_is_directory=True)
        original_read_bytes = Path.read_bytes

        def read_bytes(path: Path) -> bytes:
            assert not path.resolve().is_relative_to(relocated), path
            return original_read_bytes(path)

        def scandir(path: Path) -> AbstractContextManager[Iterator[os.DirEntry[str]]]:
            assert not path.resolve().is_relative_to(relocated), path
            return os.scandir(path)

        monkeypatch.setattr(Path, "read_bytes", read_bytes)
        monkeypatch.setattr(source_manifest_module, "os", SimpleNamespace(scandir=scandir))
        assert canonical_source_manifest(workspace) == {}
        after = _run_gates(workspace, run_dir, store, attempt=1)
        assert after[1].facts["input_digest"] != before[1].facts["input_digest"]
        _run_gates(workspace, run_dir, store, attempt=2)
        assert fake.counts() == {"G3": 3, "G4": 3, "G5": 3}
        assert not [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]


def test_run_verifier_gates_disables_reuse_when_non_volatile_symlink_present(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "symlink-source", monkeypatch)
    try:
        outside = tmp_path / "outside_module.py"
        outside.write_text("VALUE = 1\n", encoding="utf-8")
        linked = workspace / "src" / "linked.py"
        linked.symlink_to(outside)
        assert "src/linked.py" not in canonical_source_manifest(workspace)
        assert scan_gate_source(workspace).symlink_paths == ["src/linked.py"]

        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
        assert not [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]

        # An unchanged workspace with a non-volatile symlink still executes every gate.
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 2, "G4": 2, "G5": 2}
        assert len(store.list_gate_evidence(RUN_ID)) == 6
        assert not [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]

        # Editing the linked target outside the workspace cannot produce stale reuse.
        outside.write_text("VALUE = 2\n", encoding="utf-8")
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 3, "G4": 3, "G5": 3}

        # Retargeting the symlink cannot produce stale reuse.
        replacement = tmp_path / "replacement_module.py"
        replacement.write_text("VALUE = 2\n", encoding="utf-8")
        linked.unlink()
        linked.symlink_to(replacement)
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 4, "G4": 4, "G5": 4}

        # A directory symlink and a namespace directory under its linked tree cannot reuse.
        external_pkg = tmp_path / "external_pkg"
        external_pkg.mkdir()
        linked.unlink()
        linked.symlink_to(external_pkg, target_is_directory=True)
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 5, "G4": 5, "G5": 5}
        (external_pkg / "namespace_pkg").mkdir()
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 6, "G4": 6, "G5": 6}

        # Removing the symlink also reruns rather than reusing a prior symlink-workspace pass.
        linked.unlink()
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 7, "G4": 7, "G5": 7}
        assert not [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
        assert len(store.list_gate_evidence(RUN_ID)) == 21
    finally:
        store.close()


def test_parallel_gates_take_snapshot_before_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "per-gate-symlink", monkeypatch)
    try:
        link = workspace / "src" / "linked.py"
        target_a = tmp_path / "target_a.py"
        target_a.write_text("VALUE = 1\n", encoding="utf-8")
        target_b = tmp_path / "target_b.py"
        target_b.write_text("VALUE = 2\n", encoding="utf-8")

        # Save an older green G5 pass with this link path pointing at target A.
        link.symlink_to(target_a)
        first = _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}

        # Remove the link before the next call, then have G4 recreate it with target B.
        link.unlink()
        original_pytest_gate = fake.pytest_gate

        def pytest_gate(**kwargs: Any) -> GateEvidence:
            gate = original_pytest_gate(**kwargs)
            if kwargs["gate_id"] == "G4":
                if link.is_symlink() or link.exists():
                    link.unlink()
                link.symlink_to(target_b)
            return gate

        monkeypatch.setattr(gate_runner, "_gate_pytest", pytest_gate)
        second = _run_gates(workspace, run_dir, store)

        # G5 uses the unlinked snapshot taken before G4 recreated the canonical link.
        assert second[2].facts["input_digest"] != first[2].facts["input_digest"]
        assert link.is_symlink()
        assert fake.counts() == {"G3": 2, "G4": 2, "G5": 2}
        g5_rows = [row for row in store.list_gate_evidence(RUN_ID) if row["gate_id"] == "G5"]
        assert len(g5_rows) == 2
        assert not [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
    finally:
        store.close()


def test_incomplete_symlink_scan_disables_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "incomplete-scan", monkeypatch)
    try:
        snapshot = scan_gate_source(workspace)
        assert snapshot.symlink_paths == []
        assert snapshot.complete is True
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}

        real_os = os

        class _FailingOs:
            def scandir(self, path: Any) -> Any:
                del path
                raise PermissionError("simulated unreadable directory")

            def __getattr__(self, name: str) -> Any:
                return getattr(real_os, name)

        monkeypatch.setattr(source_manifest_module, "os", _FailingOs())
        blocked = scan_gate_source(workspace)
        assert blocked.symlink_paths == []
        assert blocked.complete is False

        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 2, "G4": 2, "G5": 2}
        assert len(store.list_gate_evidence(RUN_ID)) == 6
        assert not [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
    finally:
        store.close()


def test_complete_symlink_scan_cannot_reuse_passes_from_incomplete_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "scan-recovery", monkeypatch)

    def unreadable_scandir(directory: Path) -> AbstractContextManager[Iterator[os.DirEntry[str]]]:
        if directory == workspace / "src":
            raise PermissionError("simulated unreadable source directory")
        return os.scandir(directory)

    try:
        with monkeypatch.context() as scan_patch:
            scan_patch.setattr(
                source_manifest_module, "os", SimpleNamespace(scandir=unreadable_scandir)
            )
            _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
        incomplete_rows = store.list_gate_evidence(RUN_ID)
        assert len(incomplete_rows) == 3
        assert all(row["status"] == "pass" for row in incomplete_rows)

        complete_gates = _run_gates(workspace, run_dir, store, attempt=1)
        assert fake.counts() == {"G3": 2, "G4": 2, "G5": 2}
        rows = store.list_gate_evidence(RUN_ID)
        assert len(rows) == 6
        for gate_id in ("G3", "G4", "G5"):
            incomplete, complete = [row for row in rows if row["gate_id"] == gate_id]
            assert complete["status"] == "pass"
            assert (
                json.loads(incomplete["facts_json"])["input_digest"]
                != json.loads(complete["facts_json"])["input_digest"]
            )
        assert not [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]

        assert _run_gates(workspace, run_dir, store, attempt=2) == complete_gates
        assert fake.counts() == {"G3": 2, "G4": 2, "G5": 2}
        assert store.list_gate_evidence(RUN_ID) == rows
        reuse_events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
        assert len(reuse_events) == 3
    finally:
        store.close()


def test_volatile_symlink_does_not_disable_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "volatile-symlink", monkeypatch)
    try:
        outside = tmp_path / "outside.py"
        outside.write_text("VALUE = 1\n", encoding="utf-8")
        volatile = workspace / "__pycache__" / "ignored.py"
        volatile.parent.mkdir(parents=True, exist_ok=True)
        volatile.symlink_to(outside)
        assert scan_gate_source(workspace).symlink_paths == []

        _run_gates(workspace, run_dir, store)
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
        reuse_events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
        assert len(reuse_events) == 3
    finally:
        store.close()


def test_gate_input_identity_does_not_read_symlink_target_contents(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = _make_workspace(tmp_path)
    external_dir = tmp_path / "external_tree"
    nested = external_dir / "nested"
    nested.mkdir(parents=True)
    (nested / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    link = workspace / "src" / "linked_pkg"
    link.symlink_to(external_dir, target_is_directory=True)
    external_root = external_dir.resolve()
    original_read_bytes = Path.read_bytes
    target_reads: list[Path] = []

    def guarded_read_bytes(path: Path) -> bytes:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved.is_relative_to(external_root):
            target_reads.append(resolved)
            raise AssertionError("identity must not read symlink target contents")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    definition = {
        "gate_id": "G4",
        "name": "unit_tests",
        "target": "tests/unit",
        "require_contract": False,
    }
    environment = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PYTHONPATH": str(workspace / "src"),
    }
    digest = gate_input_digest(
        workspace=workspace,
        gate_id="G4",
        gate_definition=definition,
        environment=environment,
    )
    assert digest.startswith("sha256:")
    assert "src/linked_pkg" not in canonical_source_manifest(workspace)
    assert scan_gate_source(workspace).symlink_paths == ["src/linked_pkg"]
    assert target_reads == []


def test_run_verifier_gates_reruns_only_gate_with_unreadable_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "unreadable-artifact", monkeypatch)
    try:
        _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
        blocked = (run_dir / "evidence" / "attempt-0" / "G4-fake.log").resolve()
        original_read_bytes = Path.read_bytes
        raised = {"done": False}

        def read_bytes(path: Path) -> bytes:
            try:
                is_blocked = path.resolve() == blocked
            except OSError:
                is_blocked = False
            if is_blocked and not raised["done"]:
                raised["done"] = True
                raise PermissionError("simulated unreadable artifact")
            return original_read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", read_bytes)
        _run_gates(workspace, run_dir, store)
        assert raised["done"] is True
        assert fake.counts() == {"G3": 1, "G4": 2, "G5": 1}
        assert len(store.list_gate_evidence(RUN_ID)) == 4
    finally:
        store.close()


def test_run_verifier_gates_reruns_g3_when_static_definition_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "g3-definition", monkeypatch)
    try:
        first = _run_gates(workspace, run_dir, store)
        first_digests = {gate.gate_id: gate.facts["input_digest"] for gate in first}
        original_specs = gate_runner._static_quality_specs()
        changed_specs = [
            *original_specs,
            (
                [sys.executable, "-m", "ruff", "check", "--no-cache", "extra"],
                "python -m ruff check --no-cache extra",
            ),
        ]
        monkeypatch.setattr(gate_runner, "_static_quality_specs", lambda: changed_specs)
        assert gate_runner._gate_definitions()["G3"]["commands"] == [
            {"argv": argv, "display": display} for argv, display in changed_specs
        ]

        second = _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 2, "G4": 1, "G5": 1}
        assert second[0].facts["input_digest"] != first_digests["G3"]
        assert second[1].facts["input_digest"] == first_digests["G4"]
        assert second[2].facts["input_digest"] == first_digests["G5"]
        assert len(store.list_gate_evidence(RUN_ID)) == 4
        reuse_events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
        assert {event["payload_digest"] for event in reuse_events} == {
            first_digests["G4"],
            first_digests["G5"],
        }
    finally:
        store.close()


def test_run_verifier_gates_reruns_g3_when_only_argv_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "g3-argv", monkeypatch)
    try:
        first = _run_gates(workspace, run_dir, store)
        first_digests = {gate.gate_id: gate.facts["input_digest"] for gate in first}
        original_specs = gate_runner._static_quality_specs()
        first_argv, first_display = original_specs[0]
        changed_specs = [
            ([*first_argv, "--extra-flag"], first_display),
            *original_specs[1:],
        ]
        assert changed_specs[0][1] == first_display
        monkeypatch.setattr(gate_runner, "_static_quality_specs", lambda: changed_specs)
        definitions = gate_runner._gate_definitions()
        assert definitions["G3"]["commands"][0] == {
            "argv": changed_specs[0][0],
            "display": first_display,
        }

        second = _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 2, "G4": 1, "G5": 1}
        assert second[0].facts["input_digest"] != first_digests["G3"]
        assert second[1].facts["input_digest"] == first_digests["G4"]
        assert second[2].facts["input_digest"] == first_digests["G5"]
        assert len(store.list_gate_evidence(RUN_ID)) == 4
    finally:
        store.close()


def test_find_reusable_gate_enforces_g3_g5_allowlist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _workspace, run_dir, store, _fake = _setup_case(tmp_path, "allowlist", monkeypatch)
    try:
        artifact_rel = "evidence/attempt-0/G6-fake.log"
        artifact_path = run_dir / artifact_rel
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text("G6 pass\n", encoding="utf-8")
        digest = "sha256:" + "2" * 64
        facts = {
            "build_ok": True,
            "image_digest": "sha256:" + "a" * 64,
            "input_digest": digest,
        }
        artifacts = [{"path": artifact_rel, "sha256": sha256_bytes(artifact_path.read_bytes())}]
        store.record_gate_evidence(
            RUN_ID,
            gate_id="G6",
            name="container_build",
            status="pass",
            required=True,
            started_at="2026-12-27T00:00:00Z",
            finished_at="2026-12-27T00:00:00Z",
            command="fake G6",
            exit_code=0,
            facts=facts,
            artifacts=artifacts,
        )
        candidate = GateEvidence(
            gate_id="G6",
            name="container_build",
            status="pass",
            required=True,
            started_at="2026-12-27T00:00:00Z",
            finished_at="2026-12-27T00:00:00Z",
            command="fake G6",
            exit_code=0,
            facts=facts,
            artifacts=[FileDigest.model_validate(artifacts[0])],
        )
        assert gate_evidence_is_valid(candidate) is True
        assert (
            find_reusable_gate(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                gate_id="G6",
                input_digest=digest,
            )
            is None
        )
    finally:
        store.close()


def test_find_reusable_gate_rejects_corrupt_rows_and_unsafe_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, _fake = _setup_case(tmp_path, "safety", monkeypatch)
    try:
        _ = workspace
        g3_artifact = run_dir / "evidence" / "attempt-0" / "G3-fake.log"
        g3_artifact.parent.mkdir(parents=True, exist_ok=True)
        g3_artifact.write_bytes(b"G3 pass\n")
        artifact_digest = sha256_bytes(g3_artifact.read_bytes())
        facts = {
            "commands": [{"command": "fake G3", "exit_code": 0, "timed_out": False}],
            "input_digest": "sha256:" + "1" * 64,
        }

        def insert_row(*, facts_payload: Any, artifacts_payload: Any) -> int:
            return store.record_gate_evidence(
                RUN_ID,
                gate_id="G3",
                name="static_quality",
                status="pass",
                required=True,
                started_at="2026-12-27T00:00:00Z",
                finished_at="2026-12-27T00:00:00Z",
                command="fake G3",
                exit_code=0,
                facts=facts_payload,
                artifacts=artifacts_payload,
            )

        valid_artifact = [{"path": "evidence/attempt-0/G3-fake.log", "sha256": artifact_digest}]
        insert_row(facts_payload=facts, artifacts_payload=valid_artifact)
        reusable = find_reusable_gate(
            store=store,
            run_dir=run_dir,
            run_id=RUN_ID,
            gate_id="G3",
            input_digest=facts["input_digest"],
        )
        assert reusable is not None and reusable.gate_id == "G3"

        # Path traversal outside run_dir is rejected even with a matching digest.
        outside = run_dir.parent / "escape.log"
        outside.write_bytes(b"outside\n")
        insert_row(
            facts_payload=facts,
            artifacts_payload=[
                {"path": "../escape.log", "sha256": sha256_bytes(outside.read_bytes())}
            ],
        )
        assert (
            find_reusable_gate(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                gate_id="G3",
                input_digest=facts["input_digest"],
            )
            is None
        )

        # Absolute artifacts outside run_dir are rejected too.
        insert_row(
            facts_payload=facts,
            artifacts_payload=[
                {"path": str(outside.resolve()), "sha256": sha256_bytes(outside.read_bytes())}
            ],
        )
        assert (
            find_reusable_gate(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                gate_id="G3",
                input_digest=facts["input_digest"],
            )
            is None
        )

        # Empty artifact lists are not reusable.
        insert_row(facts_payload=facts, artifacts_payload=[])
        assert (
            find_reusable_gate(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                gate_id="G3",
                input_digest=facts["input_digest"],
            )
            is None
        )

        # Missing artifacts are not reusable.
        insert_row(
            facts_payload=facts,
            artifacts_payload=[
                {"path": "evidence/attempt-0/missing.log", "sha256": artifact_digest}
            ],
        )
        assert (
            find_reusable_gate(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                gate_id="G3",
                input_digest=facts["input_digest"],
            )
            is None
        )

        # Artifact resolution errors (symlink loop) are treated as not reusable.
        loop = run_dir / "evidence" / "attempt-0" / "loop.log"
        loop.symlink_to(loop)
        insert_row(
            facts_payload=facts,
            artifacts_payload=[{"path": "evidence/attempt-0/loop.log", "sha256": artifact_digest}],
        )
        assert (
            find_reusable_gate(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                gate_id="G3",
                input_digest=facts["input_digest"],
            )
            is None
        )

        # Corrupt facts_json/artifacts_json in the latest row is not reusable.
        row_id = insert_row(facts_payload=facts, artifacts_payload=valid_artifact)
        with closing(sqlite3.connect(run_dir.parent / "state.sqlite3")) as connection:
            connection.execute(
                "UPDATE gate_evidence SET facts_json = ? WHERE id = ?",
                ("{not-json", row_id),
            )
            connection.commit()
        assert (
            find_reusable_gate(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                gate_id="G3",
                input_digest=facts["input_digest"],
            )
            is None
        )
        with closing(sqlite3.connect(run_dir.parent / "state.sqlite3")) as connection:
            connection.execute(
                "UPDATE gate_evidence SET facts_json = ?, artifacts_json = ? WHERE id = ?",
                (canonical_json(facts), "{not-json", row_id),
            )
            connection.commit()
        assert (
            find_reusable_gate(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                gate_id="G3",
                input_digest=facts["input_digest"],
            )
            is None
        )
    finally:
        store.close()


def test_gate_json_write_failure_cannot_leave_a_reusable_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "gate-json-crash", monkeypatch)
    with store:
        with monkeypatch.context() as patch:
            original_replace = Path.replace

            def replace(path: Path, target: Path) -> Path:
                if target == run_dir / "evidence" / "attempt-0" / "G3.json":
                    raise InjectedCrash()
                return original_replace(path, target)

            patch.setattr(Path, "replace", replace)
            with pytest.raises(InjectedCrash):
                _run_gates(workspace, run_dir, store)

        assert store.list_gate_evidence(RUN_ID) == []
        _run_gates(workspace, run_dir, store)
        assert fake.counts()["G3"] == 2
        assert (run_dir / "evidence" / "attempt-0" / "G3.json").is_file()


def test_run_verifier_gates_persists_green_gate_before_later_gate_crashes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(tmp_path, "crash", monkeypatch)
    try:
        fake.crash_gates.add("G4")
        with pytest.raises(InjectedCrash):
            _run_gates(workspace, run_dir, store)

        crashed_rows = store.list_gate_evidence(RUN_ID)
        assert [row["gate_id"] for row in crashed_rows] == ["G3"]
        assert crashed_rows[0]["status"] == "pass"
        assert (run_dir / "evidence" / "attempt-0" / "G3-fake.log").is_file()
        assert (run_dir / "evidence" / "attempt-0" / "G3.json").is_file()
        assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}

        fake.crash_gates.clear()
        gates = _run_gates(workspace, run_dir, store)
        assert fake.counts() == {"G3": 1, "G4": 2, "G5": 2}
        assert [gate.gate_id for gate in gates] == ["G3", "G4", "G5"]
        assert all(gate.status == "pass" for gate in gates)
        assert [row["gate_id"] for row in store.list_gate_evidence(RUN_ID)] == [
            "G3",
            "G4",
            "G5",
        ]
        reuse_events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
        assert len(reuse_events) == 1
        assert reuse_events[0]["payload_digest"] == gates[0].facts["input_digest"]
    finally:
        store.close()


def test_repair_loop_reuses_green_gates_when_repair_leaves_workspace_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, run_dir, store, fake = _setup_case(
        tmp_path,
        "repair-loop",
        monkeypatch,
        statuses={"G4": "fail"},
    )
    spec = run_deterministic_validation(PINGPONG_DIR, load_template_manifest()).spec
    assert spec is not None
    monkeypatch.setattr(build_module, "run_repair_turn", lambda **_: None)
    try:
        report = build_module.run_verifier_repair_stage(
            spec=spec,
            workspace=workspace,
            policy=WorkspacePolicy(
                service_name=spec.service_name,
                package="pingpong",
                template_version="1",
                template_manifest_digest="unused",
                writable_globs=["src/**/*.py"],
            ),
            stage_config=load_stage_configs()["verifier_repair"],
            store=store,
            run_id=RUN_ID,
            run_dir=run_dir,
            adapter=ScriptedAdapter(tmp_path),
            adapter_name="scripted",
            scenario="default",
            model_alias="scripted",
            limits=_limits(max_repair_attempts=1),
            metrics=HarnessMetrics(),
            redactor=Redactor(),
        )
        assert report.status == "fail"
        assert report.repair_attempts == 1
        assert fake.counts() == {"G3": 1, "G4": 2, "G5": 1}
        assert [call["attempt"] for call in fake.calls["G4"]] == [0, 1]
        assert fake.calls["G4"][0]["input_digest"] == fake.calls["G4"][1]["input_digest"]

        gate_rows = store.list_gate_evidence(RUN_ID)
        assert [row["gate_id"] for row in gate_rows] == ["G3", "G4", "G5", "G4"]
        g4_rows = [row for row in gate_rows if row["gate_id"] == "G4"]
        g4_digests = {json.loads(row["facts_json"])["input_digest"] for row in g4_rows}
        assert len(g4_digests) == 1
        assert all(row["status"] == "fail" for row in g4_rows)

        reuse_events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "gate_reused"
        ]
        assert len(reuse_events) == 2
        assert {event["attempt"] for event in reuse_events} == {2}
    finally:
        store.close()


def _builder_rows(run_dir: Path) -> dict[str, list[dict[str, Any]]]:
    with closing(connect(run_dir)) as connection:
        return {
            "model_calls": rows(
                connection,
                "SELECT * FROM model_calls WHERE stage = 'builder' ORDER BY id",
            ),
            "tool_calls": rows(
                connection,
                "SELECT * FROM tool_calls WHERE stage = 'builder' ORDER BY id",
            ),
        }


def test_resume_verifier_reuses_persisted_green_gate_after_crash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys)

    fake = _FakeGateRuntime(run_dir)
    fake.crash_gates.add("G4")
    fake.install(monkeypatch)
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
    )

    with pytest.raises(InjectedCrash):
        resume(run_id, capsys)
    capsys.readouterr()

    with closing(connect(run_dir)) as connection:
        crashed_gates = rows(
            connection,
            "SELECT gate_id, status, facts_json FROM gate_evidence ORDER BY id",
        )
    assert [row["gate_id"] for row in crashed_gates] == ["G3"]
    assert crashed_gates[0]["status"] == "pass"
    assert run_row(run_dir, run_id)["next_stage"] == "verifier_repair"
    assert (run_dir / "evidence" / "attempt-0" / "G3-fake.log").is_file()
    assert fake.counts() == {"G3": 1, "G4": 1, "G5": 1}
    builder_before = _builder_rows(run_dir)
    assert builder_before["model_calls"]
    assert builder_before["tool_calls"]

    fake.crash_gates.clear()
    code, out, err = resume(run_id, capsys)
    assert code == 0, (out, err)
    assert "status: completed" in out
    assert fake.counts() == {"G3": 1, "G4": 2, "G5": 2}
    assert _builder_rows(run_dir) == builder_before

    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert report["overall"] == "pass"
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
    with closing(connect(run_dir)) as connection:
        reuse_events = rows(
            connection,
            "SELECT * FROM trace_events WHERE event = 'gate_reused' ORDER BY id",
        )
    assert len(reuse_events) == 1
    assert (
        reuse_events[0]["payload_digest"]
        == json.loads(crashed_gates[0]["facts_json"])["input_digest"]
    )
