from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from service_factory.gates.isolation import (
    gate_room_path,
    prepare_gate_room,
    remove_gate_rooms,
)
from service_factory.gates.source_manifest import GateSourceSnapshot, scan_gate_source


def _make_workspace(root: Path) -> Path:
    workspace = root / "workspace" / "demo"
    (workspace / "src").mkdir(parents=True)
    (workspace / "tests" / "unit").mkdir(parents=True)
    (workspace / "tests" / "empty").mkdir(parents=True)
    tool = workspace / "src" / "tool.sh"
    tool.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    tool.chmod(0o755)
    app = workspace / "src" / "app.py"
    app.write_text("VALUE = 1\n", encoding="utf-8")
    app.chmod(0o644)
    (workspace / "tests" / "unit" / ".gitkeep").write_text("", encoding="utf-8")
    (workspace / "src").chmod(0o750)
    (workspace / ".factory").mkdir()
    (workspace / ".factory" / "state.json").write_text("{}", encoding="utf-8")
    (workspace / "__pycache__").mkdir()
    (workspace / "__pycache__" / "x.pyc").write_bytes(b"cache")
    (workspace / ".coverage").write_text("coverage", encoding="utf-8")
    return workspace


def test_prepare_gate_room_reproduces_manifest_modes_and_empty_dirs(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    assert prepare_gate_room(workspace, snapshot, room) is True
    assert room.name == "demo"
    assert scan_gate_source(room) == snapshot
    assert (room / "src" / "tool.sh").stat().st_mode & 0o777 == 0o755
    assert (room / "src" / "app.py").stat().st_mode & 0o777 == 0o644
    assert (room / "src").stat().st_mode & 0o777 == 0o750
    assert (room / "tests" / "unit").is_dir()
    assert (room / "tests" / "empty").is_dir()
    assert not (room / ".factory").exists()
    assert not (room / "__pycache__").exists()
    assert not (room / ".coverage").exists()


@pytest.mark.parametrize(
    "mutation",
    ["changed-content", "missing-file", "symlinked-file", "symlinked-dir"],
)
def test_prepare_gate_room_rejects(tmp_path: Path, mutation: str) -> None:
    workspace = _make_workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "secret.txt"
    outside_file.write_text("outside\n", encoding="utf-8")
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)

    if mutation == "changed-content":
        (workspace / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    elif mutation == "missing-file":
        (workspace / "tests" / "unit" / ".gitkeep").unlink()
    elif mutation == "symlinked-file":
        (workspace / "src" / "app.py").unlink()
        (workspace / "src" / "app.py").symlink_to(outside_file)
    else:
        shutil.rmtree(workspace / "tests" / "unit")
        (workspace / "tests" / "unit").symlink_to(outside, target_is_directory=True)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert not room.exists()
    assert outside_file.read_text(encoding="utf-8") == "outside\n"
    assert sorted(item.name for item in outside.iterdir()) == ["secret.txt"]


def test_prepare_gate_room_refuses_non_cacheable_snapshot(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("VALUE = 1\n", encoding="utf-8")
    (workspace / "src" / "linked.py").symlink_to(outside)
    snapshot = scan_gate_source(workspace)
    assert snapshot.cacheable is False
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    assert prepare_gate_room(workspace, snapshot, room) is False
    assert not room.exists()


def test_prepare_gate_room_rejects_invalid_manifest_paths(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    for bad_path in ("../escape.txt", "/tmp/absolute.txt"):
        invalid = GateSourceSnapshot(
            manifest={**snapshot.manifest, bad_path: (0o644, "0" * 64)},
            symlink_paths=[],
            complete=True,
        )
        assert prepare_gate_room(workspace, invalid, room) is False
        assert not room.exists()


def test_prepare_gate_room_removes_stale_room(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    (room / "stale").mkdir(parents=True)
    (room / "stale" / "file.txt").write_text("stale", encoding="utf-8")
    assert prepare_gate_room(workspace, snapshot, room) is True
    assert not (room / "stale").exists()
    assert scan_gate_source(room) == snapshot


def test_remove_gate_rooms_removes_tree_without_following_symlink(tmp_path: Path) -> None:
    rooms_root = tmp_path / "run" / ".gate-rooms"
    (rooms_root / "G3" / "demo").mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    (rooms_root / "G3" / "demo" / "link").symlink_to(outside)
    remove_gate_rooms(rooms_root)
    assert not rooms_root.exists()
    assert outside.read_text(encoding="utf-8") == "keep"
    remove_gate_rooms(rooms_root)
