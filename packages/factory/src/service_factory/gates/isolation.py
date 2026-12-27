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
)

_ROOMS_DIR = ".gate-rooms"
_MAX_MODE = 0o7777
_SCAN_RELATIVE_SKIPS = frozenset({".factory", ".venv", ".coverage", "build", "dist", "htmlcov"})
_SCAN_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})
_SOURCE_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class _ManifestDir:
    __slots__ = ("dirs", "files", "mode")

    def __init__(self, mode: int) -> None:
        self.mode = mode
        self.dirs: dict[str, _ManifestDir] = {}
        self.files: dict[str, tuple[int, str]] = {}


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


def _validate_manifest(manifest: object) -> _ManifestDir | None:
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

    def lookup(root: _ManifestDir, relative: PurePosixPath) -> _ManifestDir | None:
        node = root
        parts = () if relative == PurePosixPath(".") else relative.parts
        for part in parts:
            child = node.dirs.get(part)
            if child is None:
                return None
            node = child
        return node

    tree = _ManifestDir(int(root_mode))
    for relative, mode in sorted(dirs, key=lambda item: (len(item[0].parts), item[0].as_posix())):
        parent = lookup(tree, relative.parent)
        if parent is None or relative.name in parent.dirs or relative.name in parent.files:
            return None
        parent.dirs[relative.name] = _ManifestDir(mode)
    for relative, mode, sha256 in sorted(files, key=lambda item: item[0].as_posix()):
        parent = lookup(tree, relative.parent)
        if parent is None or relative.name in parent.dirs or relative.name in parent.files:
            return None
        parent.files[relative.name] = (mode, sha256)
    return tree


def _validate_room_path(room: Path) -> tuple[Path, str, str] | None:
    if not room.is_absolute() or ".." in room.parts:
        return None
    gate_name = room.parent.name
    room_name = room.name
    if gate_name in {"", ".", ".."} or room_name in {"", ".", ".."}:
        return None
    rooms_root = room.parent.parent
    if rooms_root.name != _ROOMS_DIR:
        return None
    return rooms_root, gate_name, room_name


def _open_rooms_root(rooms_root: Path) -> int | None:
    run_dir = rooms_root.parent
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        run_dir_fd = os.open(run_dir, _DIR_FLAGS)
    except OSError:
        return None
    try:
        try:
            os.lstat(_ROOMS_DIR, dir_fd=run_dir_fd)
        except FileNotFoundError:
            try:
                os.mkdir(_ROOMS_DIR, 0o700, dir_fd=run_dir_fd)
            except OSError:
                return None
        except OSError:
            return None
        try:
            return os.open(_ROOMS_DIR, _DIR_FLAGS, dir_fd=run_dir_fd)
        except OSError:
            return None
    finally:
        os.close(run_dir_fd)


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
    child_fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    try:
        os.fchmod(child_fd, 0o700)
        for child in os.listdir(child_fd):
            _remove_tree_at(child_fd, child)
    finally:
        os.close(child_fd)
    os.rmdir(name, dir_fd=parent_fd)


def _remove_tree_path_nofollow(path: Path) -> None:
    """Removes a tree without following symlinks or opening directory descriptors."""

    try:
        st = os.lstat(path)
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        try:
            os.unlink(path)
        except OSError:
            pass
        return
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    try:
        names = os.listdir(path)
    except OSError:
        names = []
    for name in names:
        _remove_tree_path_nofollow(path / name)
    try:
        os.rmdir(path)
    except OSError:
        pass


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


def _copy_tree(source_fd: int, room_fd: int, node: _ManifestDir) -> None:
    for name in sorted(node.files):
        mode, expected_sha256 = node.files[name]
        source_file_fd = os.open(name, _SOURCE_FILE_FLAGS, dir_fd=source_fd)
        try:
            source_mode = os.fstat(source_file_fd).st_mode
            if not stat.S_ISREG(source_mode) or stat.S_IMODE(source_mode) != mode:
                raise ValueError("source file changed since snapshot")
            data = _read_all(source_file_fd)
        finally:
            os.close(source_file_fd)
        if sha256_bytes(data) != expected_sha256:
            raise ValueError("source file content changed since snapshot")
        target_fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=room_fd,
        )
        try:
            _write_all(target_fd, data)
            os.fchmod(target_fd, mode)
        finally:
            os.close(target_fd)

    for name in sorted(node.dirs):
        child = node.dirs[name]
        source_child_fd = os.open(name, _DIR_FLAGS, dir_fd=source_fd)
        try:
            source_mode = os.fstat(source_child_fd).st_mode
            if not stat.S_ISDIR(source_mode) or stat.S_IMODE(source_mode) != child.mode:
                raise ValueError("source directory changed since snapshot")
            os.mkdir(name, 0o700, dir_fd=room_fd)
            room_child_fd = os.open(name, _DIR_FLAGS, dir_fd=room_fd)
            try:
                os.fchmod(room_child_fd, 0o700)
                _copy_tree(source_child_fd, room_child_fd, child)
                os.fchmod(room_child_fd, child.mode)
            finally:
                os.close(room_child_fd)
        finally:
            os.close(source_child_fd)


def _copy_workspace_tree(workspace: Path, room_fd: int, tree: _ManifestDir) -> None:
    source_root_fd = os.open(workspace, _DIR_FLAGS)
    try:
        source_root_mode = os.fstat(source_root_fd).st_mode
        if not stat.S_ISDIR(source_root_mode) or stat.S_IMODE(source_root_mode) != tree.mode:
            raise ValueError("workspace root changed since snapshot")
        _copy_tree(source_root_fd, room_fd, tree)
    finally:
        os.close(source_root_fd)


def _scan_directory_fd(fd: int, prefix: str, snapshot: GateSourceSnapshot) -> None:
    try:
        names = sorted(os.listdir(fd))
    except OSError:
        snapshot.complete = False
        return
    for name in names:
        relative = f"{prefix}/{name}" if prefix else name
        if relative in _SCAN_RELATIVE_SKIPS:
            continue
        try:
            mode = os.lstat(name, dir_fd=fd).st_mode
        except OSError:
            snapshot.complete = False
            continue
        if stat.S_ISLNK(mode):
            snapshot.symlink_paths.append(relative)
            continue
        if stat.S_ISDIR(mode):
            if name in _SCAN_CACHE_DIRS:
                continue
            snapshot.manifest[relative] = stat.S_IMODE(mode)
            try:
                child_fd = os.open(name, _DIR_FLAGS, dir_fd=fd)
            except OSError:
                snapshot.complete = False
                continue
            try:
                _scan_directory_fd(child_fd, relative, snapshot)
            finally:
                os.close(child_fd)
            continue
        if not stat.S_ISREG(mode):
            snapshot.complete = False
            continue
        try:
            file_fd = os.open(name, _SOURCE_FILE_FLAGS, dir_fd=fd)
        except OSError:
            snapshot.complete = False
            continue
        try:
            file_mode = os.fstat(file_fd).st_mode
            if not stat.S_ISREG(file_mode):
                snapshot.complete = False
                continue
            data = _read_all(file_fd)
        except OSError:
            snapshot.complete = False
            continue
        finally:
            os.close(file_fd)
        snapshot.manifest[relative] = (stat.S_IMODE(file_mode), sha256_bytes(data))


def _scan_fd(root_fd: int) -> GateSourceSnapshot:
    snapshot = GateSourceSnapshot()
    try:
        root_mode = os.fstat(root_fd).st_mode
    except OSError:
        snapshot.complete = False
        return snapshot
    if not stat.S_ISDIR(root_mode):
        snapshot.complete = False
        return snapshot
    snapshot.manifest["."] = stat.S_IMODE(root_mode)
    _scan_directory_fd(root_fd, "", snapshot)
    snapshot.symlink_paths.sort()
    return snapshot


def prepare_gate_room(workspace: Path, snapshot: GateSourceSnapshot, room: Path) -> bool:
    """Builds and verifies an isolated room from a cacheable gate snapshot."""

    if not snapshot.cacheable:
        return False
    tree = _validate_manifest(snapshot.manifest)
    if tree is None:
        return False
    parsed = _validate_room_path(room)
    if parsed is None:
        return False
    rooms_root, gate_name, room_name = parsed

    root_fd: int | None = None
    gate_fd: int | None = None
    room_fd: int | None = None
    created_gate = False
    try:
        root_fd = _open_rooms_root(rooms_root)
        if root_fd is None:
            return False
        _remove_tree_at(root_fd, gate_name)
        os.mkdir(gate_name, 0o700, dir_fd=root_fd)
        created_gate = True
        gate_fd = os.open(gate_name, _DIR_FLAGS, dir_fd=root_fd)
        os.mkdir(room_name, 0o700, dir_fd=gate_fd)
        room_fd = os.open(room_name, _DIR_FLAGS, dir_fd=gate_fd)
        os.close(gate_fd)
        gate_fd = None
        os.fchmod(room_fd, 0o700)

        _copy_workspace_tree(workspace, room_fd, tree)
        os.fchmod(room_fd, tree.mode)

        source_root_fd = os.open(workspace, _DIR_FLAGS)
        try:
            if not _snapshots_match(_scan_fd(source_root_fd), snapshot):
                raise ValueError("workspace changed since snapshot")
        finally:
            os.close(source_root_fd)
        if not _snapshots_match(_scan_fd(room_fd), snapshot):
            raise ValueError("copied room does not match snapshot")
    except OSError, ValueError:
        if gate_fd is not None:
            try:
                os.close(gate_fd)
            except OSError:
                pass
            gate_fd = None
        if room_fd is not None:
            try:
                os.close(room_fd)
            except OSError:
                pass
            room_fd = None
        if root_fd is not None and created_gate:
            try:
                _remove_tree_at(root_fd, gate_name)
            except OSError:
                _remove_tree_path_nofollow(rooms_root / gate_name)
        return False
    finally:
        if gate_fd is not None:
            try:
                os.close(gate_fd)
            except OSError:
                pass
        if room_fd is not None:
            try:
                os.close(room_fd)
            except OSError:
                pass
        if root_fd is not None:
            try:
                os.close(root_fd)
            except OSError:
                pass
    return True


__all__ = [
    "gate_room_path",
    "prepare_gate_room",
    "remove_gate_rooms",
]
