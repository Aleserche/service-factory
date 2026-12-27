"""Isolated per-gate workspace rooms copied from one verified source snapshot."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path, PurePosixPath

from factory_harness.digests import sha256_bytes

from service_factory.gates.source_manifest import (
    GateSourceSnapshot,
    is_volatile_source_path,
    scan_gate_source,
)

_ROOMS_DIR = ".gate-rooms"
_MAX_MODE = 0o7777


def gate_room_path(run_dir: Path, gate_id: str, workspace: Path) -> Path:
    """Returns the isolated room path for a gate under the run directory."""

    return run_dir / _ROOMS_DIR / gate_id / workspace.name


def _make_tree_writable(path: Path) -> None:
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            mode = current.lstat().st_mode
        except OSError:
            continue
        if not stat.S_ISDIR(mode):
            continue
        try:
            current.chmod(0o700)
        except OSError:
            pass
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue


def _remove_path(path: Path) -> None:
    try:
        mode = path.lstat().st_mode
    except OSError:
        return
    try:
        if stat.S_ISDIR(mode):
            _make_tree_writable(path)
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def remove_gate_rooms(rooms_root: Path) -> None:
    """Removes the rooms tree best-effort without following symlinks."""

    _remove_path(rooms_root)


def _is_valid_mode(value: object) -> bool:
    return type(value) is int and 0 <= value <= _MAX_MODE


def _validate_relative_path(raw: object) -> PurePosixPath | None:
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        return None
    pure = PurePosixPath(raw)
    if pure.is_absolute() or ".." in pure.parts:
        return None
    if pure.as_posix() != raw:
        return None
    return pure


def _validate_manifest(
    manifest: object,
) -> tuple[int, list[tuple[PurePosixPath, int]], list[tuple[PurePosixPath, int, str]]] | None:
    if not isinstance(manifest, dict) or "." not in manifest:
        return None
    root_mode = manifest["."]
    if not _is_valid_mode(root_mode):
        return None
    dirs: list[tuple[PurePosixPath, int]] = []
    files: list[tuple[PurePosixPath, int, str]] = []
    for raw, value in manifest.items():
        if raw == ".":
            continue
        relative = _validate_relative_path(raw)
        if relative is None or is_volatile_source_path(raw):
            return None
        if type(value) is int:
            if not _is_valid_mode(value):
                return None
            dirs.append((relative, value))
        elif isinstance(value, tuple):
            if len(value) != 2:
                return None
            mode, sha256 = value
            if not _is_valid_mode(mode) or not isinstance(sha256, str):
                return None
            files.append((relative, mode, sha256))
        else:
            return None
    return int(root_mode), dirs, files


def _open_rooms_root(rooms_root: Path) -> int | None:
    try:
        st = rooms_root.lstat()
    except FileNotFoundError:
        try:
            rooms_root.mkdir(parents=True)
            st = rooms_root.lstat()
        except OSError:
            return None
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None
    try:
        return os.open(rooms_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None


def _remove_tree_at(parent_fd: int, name: str) -> None:
    """Removes one entry below a directory descriptor without following symlinks."""

    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(name, dir_fd=parent_fd)
        return
    try:
        os.chmod(name, 0o700, dir_fd=parent_fd, follow_symlinks=False)
    except OSError:
        pass
    child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        os.fchmod(child_fd, 0o700)
        for child in os.listdir(child_fd):
            _remove_tree_at(child_fd, child)
    finally:
        os.close(child_fd)
    os.rmdir(name, dir_fd=parent_fd)


def _read_all(fd: int) -> bytes:
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write while copying gate room file")
        view = view[written:]


def _snapshots_match(actual: GateSourceSnapshot, expected: GateSourceSnapshot) -> bool:
    return (
        actual.manifest == expected.manifest
        and actual.symlink_paths == expected.symlink_paths
        and actual.complete == expected.complete
    )


def prepare_gate_room(workspace: Path, snapshot: GateSourceSnapshot, room: Path) -> bool:
    """Builds and verifies an isolated room from a cacheable gate snapshot."""

    if not snapshot.cacheable:
        return False
    validated = _validate_manifest(snapshot.manifest)
    if validated is None:
        return False
    root_mode, dirs, files = validated
    gate_name = room.parent.name
    room_name = room.name
    if not gate_name or not room_name:
        return False
    rooms_root = room.parent.parent

    source_fds: list[int] = []
    room_fds: list[int] = []
    root_fd: int | None = None
    gate_fd: int | None = None
    created_gate = False
    try:
        root_fd = _open_rooms_root(rooms_root)
        if root_fd is None:
            return False
        _remove_tree_at(root_fd, gate_name)
        os.mkdir(gate_name, 0o700, dir_fd=root_fd)
        created_gate = True
        gate_fd = os.open(
            gate_name,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=root_fd,
        )
        os.mkdir(room_name, 0o700, dir_fd=gate_fd)
        room_fd = os.open(
            room_name,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=gate_fd,
        )
        room_fds.append(room_fd)
        os.fchmod(room_fd, 0o700)

        ordered_dirs = sorted(dirs, key=lambda item: (len(item[0].parts), item[0].as_posix()))
        room_dirs: dict[PurePosixPath, int] = {PurePosixPath("."): room_fd}
        for relative, _mode in ordered_dirs:
            parent_room_fd = room_dirs.get(relative.parent)
            if parent_room_fd is None:
                raise ValueError("manifest directory parent missing")
            os.mkdir(relative.name, 0o700, dir_fd=parent_room_fd)
            child_room_fd = os.open(
                relative.name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=parent_room_fd,
            )
            room_fds.append(child_room_fd)
            os.fchmod(child_room_fd, 0o700)
            room_dirs[relative] = child_room_fd

        source_root_fd = os.open(
            workspace,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        )
        source_fds.append(source_root_fd)
        source_root_mode = os.fstat(source_root_fd).st_mode
        if not stat.S_ISDIR(source_root_mode) or stat.S_IMODE(source_root_mode) != root_mode:
            raise ValueError("workspace root changed since snapshot")
        source_dirs: dict[PurePosixPath, int] = {PurePosixPath("."): source_root_fd}
        for relative, mode in ordered_dirs:
            parent_source_fd = source_dirs.get(relative.parent)
            if parent_source_fd is None:
                raise ValueError("manifest directory parent missing")
            child_source_fd = os.open(
                relative.name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=parent_source_fd,
            )
            source_fds.append(child_source_fd)
            child_mode = os.fstat(child_source_fd).st_mode
            if not stat.S_ISDIR(child_mode) or stat.S_IMODE(child_mode) != mode:
                raise ValueError("source directory changed since snapshot")
            source_dirs[relative] = child_source_fd

        source_flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
        for relative, mode, expected_sha256 in sorted(files, key=lambda item: item[0].as_posix()):
            parent_source_fd = source_dirs.get(relative.parent)
            parent_room_fd = room_dirs.get(relative.parent)
            if parent_source_fd is None or parent_room_fd is None:
                raise ValueError("manifest file parent missing")
            source_fd = os.open(relative.name, source_flags, dir_fd=parent_source_fd)
            try:
                source_mode = os.fstat(source_fd).st_mode
                if not stat.S_ISREG(source_mode) or stat.S_IMODE(source_mode) != mode:
                    raise ValueError("source file changed since snapshot")
                data = _read_all(source_fd)
            finally:
                os.close(source_fd)
            if sha256_bytes(data) != expected_sha256:
                raise ValueError("source file content changed since snapshot")
            target_fd = os.open(
                relative.name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=parent_room_fd,
            )
            try:
                _write_all(target_fd, data)
                os.fchmod(target_fd, mode)
            finally:
                os.close(target_fd)

        for relative, mode in reversed(ordered_dirs):
            os.fchmod(room_dirs[relative], mode)
        os.fchmod(room_fd, root_mode)

        if not _snapshots_match(scan_gate_source(workspace), snapshot):
            raise ValueError("workspace changed since snapshot")
        if not _snapshots_match(scan_gate_source(room), snapshot):
            raise ValueError("copied room does not match snapshot")
    except OSError, ValueError:
        if root_fd is not None and created_gate:
            try:
                _remove_tree_at(root_fd, gate_name)
            except OSError:
                pass
        return False
    finally:
        for fd in source_fds:
            os.close(fd)
        for fd in room_fds:
            os.close(fd)
        if gate_fd is not None:
            os.close(gate_fd)
        if root_fd is not None:
            os.close(root_fd)
    return True


__all__ = [
    "gate_room_path",
    "prepare_gate_room",
    "remove_gate_rooms",
]
