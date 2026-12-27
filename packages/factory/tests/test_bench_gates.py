from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from build_helpers import REPO_ROOT


@pytest.fixture
def bench_gates(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    path = REPO_ROOT / "scripts" / "bench_gates.py"
    spec = importlib.util.spec_from_file_location("service_factory_bench_gates_script", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_parallel_workspaces_require_each_gate_in_its_own_room(
    tmp_path: Path, bench_gates: ModuleType
) -> None:
    run_dir = tmp_path / "run"
    workspace = tmp_path / "workspace" / "demo"
    rooms = {gate_id: run_dir / ".gate-rooms" / gate_id / "demo" for gate_id in ("G3", "G4", "G5")}

    assert bench_gates.used_isolated_workspaces(rooms, workspace, run_dir)
    assert not bench_gates.used_isolated_workspaces({**rooms, "G3": workspace}, workspace, run_dir)
    assert not bench_gates.used_isolated_workspaces(
        {**rooms, "G3": rooms["G4"]}, workspace, run_dir
    )
    assert not bench_gates.used_isolated_workspaces({"G3": rooms["G3"]}, workspace, run_dir)


def test_benchmark_excludes_parallel_fallback_from_speedup(
    bench_gates: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(bench_gates, "_clean_environment", lambda: None)
    monkeypatch.setattr(bench_gates, "_require_docker", lambda: None)
    monkeypatch.setattr(bench_gates, "_render_fixture", lambda root: root / "workspace" / "demo")

    def run_once(workspace: Path, run_dir: Path, *, parallel_gates: bool) -> SimpleNamespace:
        isolated = parallel_gates and run_dir.parent.parent.name == "sample-2"
        return SimpleNamespace(
            passed=True,
            timings=dict.fromkeys(("G3", "G4", "G5"), 1.0),
            total=1.0 if isolated else 3.0,
            workspaces={
                gate_id: run_dir / ".gate-rooms" / gate_id / workspace.name
                if isolated
                else workspace
                for gate_id in ("G3", "G4", "G5")
            },
        )

    monkeypatch.setattr(bench_gates, "_run_once", run_once)
    assert bench_gates.main(["--samples", "2"]) == 1

    output = capsys.readouterr()
    assert "sample 1 parallel" in output.err
    assert "isolated" in output.err
    assert "pair 1 saving" not in output.out
    assert "pair 2 saving: 2.00s" in output.out
    assert "parallel faster in 1/1 valid pairs" in output.out
