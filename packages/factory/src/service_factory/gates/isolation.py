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


class _CopyFrame:
    __slots__ = (
        "dir_index",
        "dir_names",
        "file_index",
        "file_names",
        "node",
        "room_fd",
        "source_fd",
    )

    def __init__(
        self,
        source_fd: int,
        node: _ManifestDir,
        room_fd: int,
        file_names: list[str],
        dir_names: list[str],
    ) -> None:
        self.source_fd = source_fd
        self.node = node
        self.room_fd = room_fd
        self.file_names = file_names
        self.dir_names = dir_names
        self.file_index = 0
        self.dir_index = 0


class _ScanFrame:
    __slots__ = ("fd", "index", "names", "owns_fd", "prefix")

    def __init__(self, fd: int, prefix: str, names: list[str], *, owns_fd: bool) -> None:
        self.fd = fd
        self.prefix = prefix
        self.names = names
        self.owns_fd = owns_fd
        self.index = 0


class _RemoveFrame:
    __slots__ = ("fd", "index", "name", "names", "parent_fd")

    def __init__(self, fd: int, parent_fd: int, name: str, names: list[str]) -> None:
        self.fd = fd
        self.parent_fd = parent_fd
        self.name = name
        self.names = names
        self.index = 0


class _RoomCreation:
    __slots__ = (
        "created_dir_entries",
        "created_files",
        "created_gate",
        "created_room",
        "gate_fd",
        "gate_name",
        "owned_fds",
        "room_fd",
        "room_name",
        "root_fd",
    )

    def __init__(self, root_fd: int, gate_name: str, room_name: str) -> None:
        self.root_fd = root_fd
        self.gate_name = gate_name
        self.room_name = room_name
        self.gate_fd: int | None = None
        self.room_fd: int | None = None
        self.created_gate = False
        self.created_room = False
        self.created_dir_entries: list[tuple[int, str, int | None]] = []
        self.created_files: list[tuple[int, str]] = []
        self.owned_fds: set[int] = {root_fd}

    def open_dir(self, name: str, *, dir_fd: int) -> int:
        fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
        self.owned_fds.add(fd)
        return fd

    def close_owned(self, fd: int | None) -> None:
        if fd is None or fd not in self.owned_fds:
            return
        self.owned_fds.remove(fd)
        try:
            os.close(fd)
        except OSError:
            pass

    def cleanup(self) -> None:
        room_dir_fds: list[int] = []
        if self.room_fd is not None:
            room_dir_fds.append(self.room_fd)
        room_dir_fds.extend(fd for _, _, fd in self.created_dir_entries if fd is not None)
        for fd in room_dir_fds:
            try:
                os.fchmod(fd, 0o700)
            except OSError:
                pass
        for parent_fd, name in reversed(self.created_files):
            try:
                os.unlink(name, dir_fd=parent_fd)
            except OSError:
                pass
        for parent_fd, name, child_fd in reversed(self.created_dir_entries):
            if child_fd is not None:
                self.close_owned(child_fd)
            _remove_created_dir_entry(parent_fd, name)
        if self.room_fd is not None:
            self.close_owned(self.room_fd)
            self.room_fd = None
        if self.created_room and self.gate_fd is not None:
            _remove_created_dir_entry(self.gate_fd, self.room_name)
        if self.gate_fd is not None:
            self.close_owned(self.gate_fd)
            self.gate_fd = None
        if self.created_gate:
            _remove_created_dir_entry(self.root_fd, self.gate_name)

    def close_all(self) -> None:
        for fd in list(self.owned_fds):
            self.close_owned(fd)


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


def _remove_created_dir_entry(parent_fd: int, name: str) -> None:
    try:
        os.rmdir(name, dir_fd=parent_fd)
        return
    except OSError:
        pass
    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except OSError:
        return
    if stat.S_ISLNK(st.st_mode):
        try:
            os.unlink(name, dir_fd=parent_fd)
        except OSError:
            pass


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
    root_fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    open_fds: set[int] = {root_fd}
    try:
        stack = [_RemoveFrame(root_fd, parent_fd, name, sorted(os.listdir(root_fd)))]
        while stack:
            frame = stack[-1]
            if frame.index < len(frame.names):
                child_name = frame.names[frame.index]
                frame.index += 1
                try:
                    child_mode = os.lstat(child_name, dir_fd=frame.fd).st_mode
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(child_mode):
                    try:
                        os.chmod(child_name, 0o700, dir_fd=frame.fd, follow_symlinks=False)
                    except OSError:
                        pass
                    child_fd = os.open(child_name, _DIR_FLAGS, dir_fd=frame.fd)
                    open_fds.add(child_fd)
                    try:
                        os.fchmod(child_fd, 0o700)
                        child_names = sorted(os.listdir(child_fd))
                    except BaseException:
                        os.close(child_fd)
                        open_fds.discard(child_fd)
                        raise
                    stack.append(_RemoveFrame(child_fd, frame.fd, child_name, child_names))
                else:
                    os.unlink(child_name, dir_fd=frame.fd)
                continue
            stack.pop()
            os.close(frame.fd)
            open_fds.discard(frame.fd)
            os.rmdir(frame.name, dir_fd=frame.parent_fd)
    finally:
        for fd in list(open_fds):
            try:
                os.close(fd)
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


def _same_directory(fd_a: int, fd_b: int) -> bool:
    stat_a = os.fstat(fd_a)
    stat_b = os.fstat(fd_b)
    return (
        stat.S_ISDIR(stat_a.st_mode)
        and stat.S_ISDIR(stat_b.st_mode)
        and (stat_a.st_dev, stat_a.st_ino) == (stat_b.st_dev, stat_b.st_ino)
    )


def _copy_workspace_tree(
    workspace: Path,
    room_fd: int,
    tree: _ManifestDir,
    build: _RoomCreation,
) -> None:
    open_source_fds: set[int] = set()
    try:
        root_source_fd = os.open(workspace, _DIR_FLAGS)
        open_source_fds.add(root_source_fd)
        root_mode = os.fstat(root_source_fd).st_mode
        if not stat.S_ISDIR(root_mode) or stat.S_IMODE(root_mode) != tree.mode:
            raise ValueError("workspace root changed since snapshot")
        stack = [
            _CopyFrame(
                root_source_fd,
                tree,
                room_fd,
                sorted(tree.files),
                sorted(tree.dirs),
            )
        ]
        while stack:
            frame = stack[-1]
            if frame.file_index < len(frame.file_names):
                name = frame.file_names[frame.file_index]
                frame.file_index += 1
                mode, expected_sha256 = frame.node.files[name]
                source_file_fd = os.open(name, _SOURCE_FILE_FLAGS, dir_fd=frame.source_fd)
                open_source_fds.add(source_file_fd)
                try:
                    source_mode = os.fstat(source_file_fd).st_mode
                    if not stat.S_ISREG(source_mode) or stat.S_IMODE(source_mode) != mode:
                        raise ValueError("source file changed since snapshot")
                    data = _read_all(source_file_fd)
                finally:
                    open_source_fds.discard(source_file_fd)
                    os.close(source_file_fd)
                if sha256_bytes(data) != expected_sha256:
                    raise ValueError("source file content changed since snapshot")
                target_fd = os.open(
                    name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=frame.room_fd,
                )
                build.created_files.append((frame.room_fd, name))
                try:
                    _write_all(target_fd, data)
                    os.fchmod(target_fd, mode)
                finally:
                    os.close(target_fd)
                continue
            if frame.dir_index < len(frame.dir_names):
                name = frame.dir_names[frame.dir_index]
                frame.dir_index += 1
                child = frame.node.dirs[name]
                source_child_fd = os.open(name, _DIR_FLAGS, dir_fd=frame.source_fd)
                open_source_fds.add(source_child_fd)
                source_mode = os.fstat(source_child_fd).st_mode
                if not stat.S_ISDIR(source_mode) or stat.S_IMODE(source_mode) != child.mode:
                    raise ValueError("source directory changed since snapshot")
                os.mkdir(name, 0o700, dir_fd=frame.room_fd)
                build.created_dir_entries.append((frame.room_fd, name, None))
                room_child_fd = build.open_dir(name, dir_fd=frame.room_fd)
                build.created_dir_entries[-1] = (frame.room_fd, name, room_child_fd)
                os.fchmod(room_child_fd, 0o700)
                stack.append(
                    _CopyFrame(
                        source_child_fd,
                        child,
                        room_child_fd,
                        sorted(child.files),
                        sorted(child.dirs),
                    )
                )
                continue
            stack.pop()
            if frame.source_fd in open_source_fds:
                open_source_fds.remove(frame.source_fd)
                os.close(frame.source_fd)
            if frame.node is not tree:
                os.fchmod(frame.room_fd, frame.node.mode)
    finally:
        for fd in list(open_source_fds):
            try:
                os.close(fd)
            except OSError:
                pass
        open_source_fds.clear()


def _scan_directory_fd(root_fd: int, snapshot: GateSourceSnapshot) -> None:
    try:
        root_names = sorted(os.listdir(root_fd))
    except OSError:
        snapshot.complete = False
        return
    stack = [_ScanFrame(root_fd, "", root_names, owns_fd=False)]
    try:
        while stack:
            frame = stack[-1]
            if frame.index >= len(frame.names):
                stack.pop()
                if frame.owns_fd:
                    os.close(frame.fd)
                continue
            name = frame.names[frame.index]
            frame.index += 1
            relative = f"{frame.prefix}/{name}" if frame.prefix else name
            if relative in _SCAN_RELATIVE_SKIPS:
                continue
            try:
                stat_mode = os.lstat(name, dir_fd=frame.fd).st_mode
            except OSError:
                snapshot.complete = False
                continue
            if stat.S_ISLNK(stat_mode):
                snapshot.symlink_paths.append(relative)
                continue
            if stat.S_ISDIR(stat_mode):
                if name in _SCAN_CACHE_DIRS:
                    continue
                try:
                    child_fd = os.open(name, _DIR_FLAGS, dir_fd=frame.fd)
                except OSError:
                    snapshot.complete = False
                    continue
                child_names: list[str] | None = None
                opened_mode = 0
                try:
                    opened_mode = os.fstat(child_fd).st_mode
                    if stat.S_ISDIR(opened_mode) and stat.S_IMODE(opened_mode) == stat.S_IMODE(
                        stat_mode
                    ):
                        child_names = sorted(os.listdir(child_fd))
                except OSError:
                    child_names = None
                if child_names is None:
                    snapshot.complete = False
                    os.close(child_fd)
                    continue
                snapshot.manifest[relative] = stat.S_IMODE(opened_mode)
                stack.append(_ScanFrame(child_fd, relative, child_names, owns_fd=True))
                continue
            if not stat.S_ISREG(stat_mode):
                snapshot.complete = False
                continue
            try:
                file_fd = os.open(name, _SOURCE_FILE_FLAGS, dir_fd=frame.fd)
            except OSError:
                snapshot.complete = False
                continue
            try:
                file_mode = os.fstat(file_fd).st_mode
                if not stat.S_ISREG(file_mode) or stat.S_IMODE(file_mode) != stat.S_IMODE(
                    stat_mode
                ):
                    snapshot.complete = False
                    continue
                data = _read_all(file_fd)
            except OSError:
                snapshot.complete = False
                continue
            finally:
                os.close(file_fd)
            snapshot.manifest[relative] = (stat.S_IMODE(file_mode), sha256_bytes(data))
    finally:
        for frame in stack:
            if frame.owns_fd:
                try:
                    os.close(frame.fd)
                except OSError:
                    pass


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
    _scan_directory_fd(root_fd, snapshot)
    snapshot.symlink_paths.sort()
    return snapshot


def _verify_room_path(
    root_fd: int,
    gate_fd: int,
    gate_name: str,
    room_fd: int,
    room_name: str,
) -> None:
    reopened_gate_fd = os.open(gate_name, _DIR_FLAGS, dir_fd=root_fd)
    try:
        if not _same_directory(gate_fd, reopened_gate_fd):
            raise ValueError("gate room parent replaced")
        reopened_room_fd = os.open(room_name, _DIR_FLAGS, dir_fd=reopened_gate_fd)
        try:
            if not _same_directory(room_fd, reopened_room_fd):
                raise ValueError("gate room path replaced")
        finally:
            os.close(reopened_room_fd)
    finally:
        os.close(reopened_gate_fd)


def _verify_rooms_root(rooms_root: Path, root_fd: int) -> None:
    # O_NOFOLLOW applies to the final component of each open, so walk from
    # the anchor. O_PATH allows traversal through search-only ancestors.
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    components = rooms_root.parts[1:]
    chain_fds = [os.open(rooms_root.anchor, flags)]
    try:
        for component in components:
            chain_fds.append(os.open(component, flags, dir_fd=chain_fds[-1]))
        if not _same_directory(root_fd, chain_fds[-1]):
            raise ValueError("gate rooms root replaced")

        # A descriptor can still point into an ancestor detached during the
        # walk. Recheck each link in its opened parent, ending at the anchor.
        for index in reversed(range(len(components))):
            entry = os.stat(components[index], dir_fd=chain_fds[index], follow_symlinks=False)
            child = os.fstat(chain_fds[index + 1])
            if not stat.S_ISDIR(entry.st_mode) or not os.path.samestat(entry, child):
                raise ValueError("gate rooms root path replaced")
    finally:
        for fd in reversed(chain_fds):
            os.close(fd)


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
    root_fd = _open_rooms_root(rooms_root)
    if root_fd is None:
        return False
    build = _RoomCreation(root_fd, gate_name, room_name)
    try:
        _remove_tree_at(root_fd, gate_name)
        os.mkdir(gate_name, 0o700, dir_fd=root_fd)
        build.created_gate = True
        build.gate_fd = build.open_dir(gate_name, dir_fd=root_fd)
        os.mkdir(room_name, 0o700, dir_fd=build.gate_fd)
        build.created_room = True
        build.room_fd = build.open_dir(room_name, dir_fd=build.gate_fd)
        os.fchmod(build.room_fd, 0o700)

        _copy_workspace_tree(workspace, build.room_fd, tree, build)
        os.fchmod(build.room_fd, tree.mode)

        source_root_fd = os.open(workspace, _DIR_FLAGS)
        try:
            if not _snapshots_match(_scan_fd(source_root_fd), snapshot):
                raise ValueError("workspace changed since snapshot")
        finally:
            os.close(source_root_fd)
        if not _snapshots_match(_scan_fd(build.room_fd), snapshot):
            raise ValueError("copied room does not match snapshot")
        if build.gate_fd is None:
            raise ValueError("gate room descriptor missing")
        _verify_room_path(root_fd, build.gate_fd, gate_name, build.room_fd, room_name)
        _verify_rooms_root(rooms_root, root_fd)
    except Exception:
        try:
            build.cleanup()
        except Exception:
            pass
        return False
    finally:
        build.close_all()
    return True


__all__ = [
    "gate_room_path",
    "prepare_gate_room",
    "remove_gate_rooms",
]
