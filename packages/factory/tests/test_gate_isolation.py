from __future__ import annotations

import errno
import os
import shutil
from pathlib import Path

import pytest
from service_factory.gates import isolation as isolation_module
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


def test_gate_snapshot_scans_agree_on_exclusions(tmp_path: Path) -> None:
    for name in (".factory", ".venv", "build", "dist", "htmlcov"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "ignored").touch()
    (tmp_path / ".coverage").symlink_to("missing")
    for relative in ("__pycache__", "src/.pytest_cache", "src/.ruff_cache", "src/.mypy_cache"):
        cache = tmp_path / relative
        cache.mkdir(parents=True)
        (cache / "ignored").touch()
    (tmp_path / "src" / "build").mkdir()
    (tmp_path / "src" / "build" / "kept.py").touch()
    (tmp_path / "src" / "__pycache__").touch()
    (tmp_path / ".pytest_cache").symlink_to("src", target_is_directory=True)
    (tmp_path / "app.py").touch()

    snapshot = scan_gate_source(tmp_path)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert isolation_module._scan_fd(fd) == snapshot
    finally:
        os.close(fd)
    assert snapshot.complete
    assert snapshot.symlink_paths == [".pytest_cache"]
    assert set(snapshot.manifest) == {
        ".",
        "app.py",
        "src",
        "src/__pycache__",
        "src/build",
        "src/build/kept.py",
    }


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


def test_prepare_gate_room_closes_stale_gate_fd_when_listing_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    room.mkdir(parents=True)
    stale_file = room / "stale.txt"
    stale_file.write_text("stale", encoding="utf-8")
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("keep", encoding="utf-8")
    outside_link = room.parent / "outside-link"
    outside_link.symlink_to(outside_file)
    gate_stat = room.parent.stat()
    real_listdir = os.listdir
    stale_fd = None

    def failing_listdir(path: str | bytes | int) -> list[str] | list[bytes]:
        nonlocal stale_fd
        if isinstance(path, int) and os.path.samestat(os.fstat(path), gate_stat):
            stale_fd = path
            raise OSError(errno.EMFILE, "Too many open files")
        return real_listdir(path)

    monkeypatch.setattr(isolation_module.os, "listdir", failing_listdir)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert stale_fd is not None
    with pytest.raises(OSError) as error:
        os.fstat(stale_fd)
    assert error.value.errno == errno.EBADF
    assert stale_file.read_text(encoding="utf-8") == "stale"
    assert outside_link.is_symlink()
    assert outside_file.read_text(encoding="utf-8") == "keep"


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


def test_remove_gate_rooms_refuses_symlinked_run_ancestor(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside_rooms = outside / "run" / ".gate-rooms"
    outside_rooms.mkdir(parents=True, mode=0o750)
    sentinel = outside_rooms / "sentinel"
    sentinel.write_text("keep", encoding="utf-8")
    runs = tmp_path / "runs"
    runs.symlink_to(outside, target_is_directory=True)

    remove_gate_rooms(runs / "run" / ".gate-rooms")

    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert outside_rooms.stat().st_mode & 0o777 == 0o750


def test_remove_gate_rooms_uses_descriptor_fallback_when_read_open_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not (hasattr(os, "O_PATH") and Path("/proc/self/fd").is_dir()):
        return
    rooms_root = tmp_path / "run" / ".gate-rooms"
    stale = rooms_root / "stale"
    stale.mkdir(parents=True)
    (stale / "old.txt").write_text("stale", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    (stale / "link").symlink_to(outside)
    stale.chmod(0o000)
    rooms_root.chmod(0o000)

    real_open = os.open
    path_flag = isolation_module._PATH
    denied: set[str] = set()

    def deny_first_read(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        if isinstance(path, str) and path in {".gate-rooms", "stale"}:
            if not (flags & path_flag) and path not in denied:
                denied.add(path)
                raise PermissionError(errno.EACCES, "simulated unreadable directory")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(isolation_module.os, "open", deny_first_read)
    remove_gate_rooms(rooms_root)
    assert denied == {".gate-rooms", "stale"}
    assert not rooms_root.exists()
    assert outside.read_text(encoding="utf-8") == "keep"


def test_prepare_gate_room_unlinks_symlinked_gate_parent(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    run_dir = tmp_path / "run"
    rooms_root = run_dir / ".gate-rooms"
    rooms_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside_demo = outside / "demo"
    outside_demo.mkdir(parents=True)
    sentinel = outside_demo / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    (rooms_root / "G3").symlink_to(outside, target_is_directory=True)
    room = gate_room_path(run_dir, "G3", workspace)

    assert prepare_gate_room(workspace, snapshot, room) is True
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert sorted(item.name for item in outside_demo.iterdir()) == ["sentinel.txt"]
    assert (rooms_root / "G3").is_dir()
    assert not (rooms_root / "G3").is_symlink()
    assert room.resolve() == (rooms_root / "G3" / "demo").resolve()
    assert scan_gate_source(room) == snapshot


@pytest.mark.parametrize("added", ["file", "symlink"])
def test_prepare_gate_room_rejects_entries_added_after_snapshot(tmp_path: Path, added: str) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    if added == "file":
        (workspace / "src" / "added.py").write_text("ADDED = 1\n", encoding="utf-8")
    else:
        (workspace / "src" / "added.py").symlink_to(outside)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert not room.exists()
    assert outside.read_text(encoding="utf-8") == "outside"


def test_prepare_gate_room_rejects_file_swapped_to_symlink_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    outside_file = tmp_path / "outside_app.py"
    outside_file.write_text("VALUE = 1\n", encoding="utf-8")
    real_open = os.open
    swapped = False

    def swapping_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if (
            not swapped
            and path == "app.py"
            and dir_fd is not None
            and (flags & os.O_ACCMODE) == os.O_RDONLY
        ):
            swapped = True
            source = workspace / "src" / "app.py"
            source.unlink()
            source.symlink_to(outside_file)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(isolation_module.os, "open", swapping_open)
    assert prepare_gate_room(workspace, snapshot, room) is False
    assert swapped is True
    assert not room.exists()
    assert outside_file.read_text(encoding="utf-8") == "VALUE = 1\n"


@pytest.mark.parametrize("volatile_name", ["coverage.xml", "report.json"])
def test_prepare_gate_room_rejects_volatile_manifest_entries(
    tmp_path: Path, volatile_name: str
) -> None:
    workspace = _make_workspace(tmp_path)
    (workspace / volatile_name).write_text("volatile", encoding="utf-8")
    snapshot = scan_gate_source(workspace)
    assert volatile_name in snapshot.manifest
    assert snapshot.cacheable is True
    room = gate_room_path(tmp_path / "run", "G3", workspace)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert not room.exists()


def test_prepare_gate_room_rejects_wrong_rooms_root_without_touching_outside(
    tmp_path: Path,
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    outside_root = tmp_path / "outside-root"
    outside_demo = outside_root / "G3" / workspace.name
    outside_demo.mkdir(parents=True)
    sentinel = outside_demo / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    room = outside_root / "G3" / workspace.name

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert sorted(item.name for item in outside_demo.iterdir()) == ["sentinel.txt"]


def test_prepare_gate_room_rejects_dotdot_room_path_without_touching_outside(
    tmp_path: Path,
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    run_dir = tmp_path / "run"
    (run_dir / ".gate-rooms").mkdir(parents=True)
    sentinel = run_dir / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    room = run_dir / ".gate-rooms" / ".." / "demo"
    assert ".." in room.parts

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_prepare_gate_room_rejects_symlink_swap_during_canonical_revalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    outside_file = tmp_path / "outside_app.py"
    outside_file.write_text("VALUE = 1\n", encoding="utf-8")
    outside_resolved = outside_file.resolve()
    real_open = os.open
    app_opens = 0

    def swapping_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal app_opens
        if path == "app.py" and dir_fd is not None and (flags & os.O_ACCMODE) == os.O_RDONLY:
            app_opens += 1
            if app_opens == 2:
                source = workspace / "src" / "app.py"
                source.unlink()
                source.symlink_to(outside_file)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    real_read_bytes = Path.read_bytes

    def guarded_read_bytes(self: Path) -> bytes:
        if self.resolve() == outside_resolved:
            raise AssertionError("outside file read through symlink")
        return real_read_bytes(self)

    monkeypatch.setattr(isolation_module.os, "open", swapping_open)
    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert app_opens == 2
    assert not room.exists()
    assert not room.parent.exists()
    assert outside_file.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_prepare_gate_room_cleans_partial_room_when_open_fails_midway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    real_open = os.open
    exhausted = False

    def failing_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal exhausted
        if exhausted or (
            path == "app.py" and dir_fd is not None and (flags & os.O_ACCMODE) == os.O_RDONLY
        ):
            exhausted = True
            raise OSError(errno.EMFILE, "Too many open files")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    real_listdir = os.listdir

    def failing_listdir(path: str | bytes | int) -> list[str] | list[bytes]:
        if exhausted:
            raise OSError(errno.EMFILE, "Too many open files")
        return real_listdir(path)

    monkeypatch.setattr(isolation_module.os, "open", failing_open)
    monkeypatch.setattr(isolation_module.os, "listdir", failing_listdir)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert exhausted is True
    assert not room.exists()
    assert not room.parent.exists()


def test_prepare_gate_room_rejects_directory_mode_change_during_revalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    real_open = os.open
    src_opens = 0

    def changing_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal src_opens
        if path == "src" and dir_fd is not None and flags & os.O_DIRECTORY:
            src_opens += 1
            if src_opens == 3:
                (workspace / "src").chmod(0o755)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(isolation_module.os, "open", changing_open)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert src_opens == 3
    assert not room.exists()
    assert not room.parent.exists()


def test_prepare_gate_room_cleanup_does_not_follow_replaced_rooms_root_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    run_dir = tmp_path / "run"
    rooms_root = run_dir / ".gate-rooms"
    outside = tmp_path / "outside"
    outside_demo = outside / "G3" / workspace.name
    outside_demo.mkdir(parents=True)
    sentinel = outside_demo / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    room = gate_room_path(run_dir, "G3", workspace)
    real_open = os.open
    failed = False

    def replacing_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal failed
        if (
            not failed
            and path == "app.py"
            and dir_fd is not None
            and (flags & os.O_ACCMODE) == os.O_RDONLY
        ):
            failed = True
            rooms_root.rename(run_dir / ".gate-rooms-real")
            rooms_root.symlink_to(outside, target_is_directory=True)
            raise OSError(errno.EMFILE, "Too many open files")
        if failed:
            raise OSError(errno.EMFILE, "Too many open files")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(isolation_module.os, "open", replacing_open)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert failed is True
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert sorted(item.name for item in outside_demo.iterdir()) == ["sentinel.txt"]
    assert not (run_dir / ".gate-rooms-real" / "G3").exists()


def test_prepare_gate_room_rejects_room_path_replaced_during_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    outside = tmp_path / "outside_room"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    real_open = os.open
    app_opens = 0
    swapped = False

    def swapping_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal app_opens, swapped
        if path == "app.py" and dir_fd is not None and (flags & os.O_ACCMODE) == os.O_RDONLY:
            app_opens += 1
            if app_opens == 2:
                room.rename(tmp_path / "swapped_room")
                room.symlink_to(outside, target_is_directory=True)
                swapped = True
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(isolation_module.os, "open", swapping_open)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert swapped is True
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert sorted(item.name for item in outside.iterdir()) == ["sentinel.txt"]
    assert not room.exists()
    assert not (tmp_path / "run" / ".gate-rooms" / "G3").exists()


@pytest.mark.parametrize("replacement", ["directory", "symlink", "ancestor-symlink"])
def test_prepare_gate_room_rejects_rooms_root_replaced_during_revalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement: str
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "runs" / "run", "G3", workspace)
    rooms_root = room.parent.parent
    replaced_path = rooms_root if replacement != "ancestor-symlink" else tmp_path / "runs"
    original_path = tmp_path / "detached"
    outside_path = tmp_path / "outside"
    relative_room = room.relative_to(replaced_path)
    outside_room = outside_path / relative_room
    outside_room.mkdir(parents=True)
    (outside_room / "sentinel.txt").write_text("keep", encoding="utf-8")
    real_scan = isolation_module._scan_fd
    workspace_stat = workspace.stat()

    def swapping_scan(fd: int) -> GateSourceSnapshot:
        if os.path.samestat(os.fstat(fd), workspace_stat):
            replaced_path.rename(original_path)
            if replacement == "directory":
                outside_path.rename(replaced_path)
            else:
                replaced_path.symlink_to(outside_path, target_is_directory=True)
        return real_scan(fd)

    monkeypatch.setattr(isolation_module, "_scan_fd", swapping_scan)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert (room / "sentinel.txt").read_text(encoding="utf-8") == "keep"
    assert sorted(item.name for item in room.iterdir()) == ["sentinel.txt"]
    assert original_path.is_dir()
    assert not (original_path / relative_room.parent).exists()


@pytest.mark.parametrize("replacement", ["directory", "symlink"])
def test_prepare_gate_room_rejects_ancestor_replaced_during_path_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement: str
) -> None:
    workspace = _make_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    runs_dir = tmp_path / "runs"
    room = gate_room_path(runs_dir / "run", "G3", workspace)
    relative_room = room.relative_to(runs_dir)
    detached_runs = tmp_path / "detached"
    outside_runs = tmp_path / "outside"
    outside_room = outside_runs / relative_room
    outside_room.mkdir(parents=True)
    (outside_room / "sentinel.txt").write_text("keep", encoding="utf-8")
    real_open = os.open

    def swapping_open(
        path: str | bytes,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if path == runs_dir.name and dir_fd is not None:
            runs_dir.rename(detached_runs)
            if replacement == "directory":
                outside_runs.rename(runs_dir)
            else:
                runs_dir.symlink_to(outside_runs, target_is_directory=True)
        return fd

    monkeypatch.setattr(isolation_module.os, "open", swapping_open)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert (room / "sentinel.txt").read_text(encoding="utf-8") == "keep"
    assert sorted(item.name for item in room.iterdir()) == ["sentinel.txt"]
    assert detached_runs.is_dir()
    assert not (detached_runs / relative_room.parent.parent).exists()


def _make_deep_workspace(tmp_path: Path) -> tuple[Path, Path]:
    workspace = tmp_path / "workspace" / "demo"
    workspace.mkdir(parents=True)
    current = workspace
    for _ in range(1100):
        current = current / "d"
        current.mkdir()
    leaf = current / "leaf.txt"
    leaf.write_text("leaf\n", encoding="utf-8")
    return workspace, leaf


def test_prepare_gate_room_handles_deep_tree_iteratively(tmp_path: Path) -> None:
    workspace, _ = _make_deep_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)

    assert prepare_gate_room(workspace, snapshot, room) is True
    assert scan_gate_source(room) == snapshot


def test_prepare_gate_room_cleans_partial_deep_tree_on_copy_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, source_leaf = _make_deep_workspace(tmp_path)
    snapshot = scan_gate_source(workspace)
    room = gate_room_path(tmp_path / "run", "G3", workspace)
    room_leaf = room / source_leaf.relative_to(workspace)
    real_write = os.write
    partial_leaf_written = False

    def failing_write(fd: int, data: memoryview) -> int:
        nonlocal partial_leaf_written
        real_write(fd, data[:1])
        partial_leaf_written = room_leaf.read_bytes() == b"l"
        raise RuntimeError("injected failure after partial deep leaf write")

    monkeypatch.setattr(isolation_module.os, "write", failing_write)

    assert prepare_gate_room(workspace, snapshot, room) is False
    assert partial_leaf_written
    assert not room.exists()
    assert not room.parent.exists()
