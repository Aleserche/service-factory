"""Isolated per-gate workspace rooms copied from one verified source snapshot."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path, PurePosixPath

from factory_harness.digests import sha256_bytes

from service_factory.gates.source_manifest import GateSourceSnapshot, scan_gate_source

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
        if relative is None:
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


def prepare_gate_room(workspace: Path, snapshot: GateSourceSnapshot, room: Path) -> bool:
    """Builds and verifies an isolated room from a cacheable gate snapshot."""

    if not snapshot.cacheable:
        return False
    validated = _validate_manifest(snapshot.manifest)
    if validated is None:
        return False
    root_mode, dirs, files = validated
    try:
        _remove_path(room)
        parent = room.parent
        if parent != room and parent != Path(parent.anchor) and len(parent.parts) > 1:
            _remove_path(parent)
        room.mkdir(parents=True, exist_ok=True)
        os.chmod(room, 0o700)

        workspace_mode = workspace.lstat().st_mode
        if not stat.S_ISDIR(workspace_mode) or stat.S_IMODE(workspace_mode) != root_mode:
            raise ValueError("workspace root changed since snapshot")

        ordered_dirs = sorted(dirs, key=lambda item: (len(item[0].parts), item[0].as_posix()))
        for relative, mode in ordered_dirs:
            source_dir = workspace / Path(*relative.parts)
            source_mode = source_dir.lstat().st_mode
            if not stat.S_ISDIR(source_mode) or stat.S_IMODE(source_mode) != mode:
                raise ValueError("source directory changed since snapshot")
            target_dir = room / Path(*relative.parts)
            target_dir.mkdir(mode=0o700)
            os.chmod(target_dir, 0o700)

        for relative, mode, expected_sha256 in sorted(files, key=lambda item: item[0].as_posix()):
            source_file = workspace / Path(*relative.parts)
            source_mode = source_file.lstat().st_mode
            if not stat.S_ISREG(source_mode):
                raise ValueError("source file is not a regular file")
            if stat.S_IMODE(source_mode) != mode:
                raise ValueError("source file mode changed since snapshot")
            data = source_file.read_bytes()
            if sha256_bytes(data) != expected_sha256:
                raise ValueError("source file content changed since snapshot")
            target_file = room / Path(*relative.parts)
            target_file.write_bytes(data)
            os.chmod(target_file, mode)

        for relative, mode in reversed(ordered_dirs):
            os.chmod(room / Path(*relative.parts), mode)
        os.chmod(room, root_mode)

        actual = scan_gate_source(room)
        if (
            actual.manifest != snapshot.manifest
            or actual.symlink_paths != snapshot.symlink_paths
            or actual.complete != snapshot.complete
        ):
            raise ValueError("copied room does not match snapshot")
    except OSError, ValueError:
        _remove_path(room)
        return False
    return True


__all__ = [
    "gate_room_path",
    "prepare_gate_room",
    "remove_gate_rooms",
]
