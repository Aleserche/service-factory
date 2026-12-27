"""Isolated per-gate workspace rooms copied from one verified source snapshot."""

from __future__ import annotations

import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from factory_harness.digests import sha256_bytes

from service_factory.gates.source_manifest import (
    GateSourceSnapshot,
    is_gate_snapshot_excluded,
    is_volatile_source_path,
)

_ROOMS_DIR = ".gate-rooms"
_MAX_MODE = 0o7777
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_PATH = getattr(os, "O_PATH", 0)
_SOURCE_FILE_FLAGS = os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
_DIR_FLAGS = os.O_RDONLY | _DIRECTORY | _NOFOLLOW
_ANCESTOR_FLAGS = _PATH | _DIR_FLAGS
_ROOMS_SUPPORTED = (
    bool(_NOFOLLOW and _DIRECTORY)
    and {os.open, os.mkdir, os.lstat, os.unlink, os.rmdir} <= os.supports_dir_fd
    and os.listdir in os.supports_fd
    and hasattr(os, "fchmod")
)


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
        self.owned_fds: set[int] = set()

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


def remove_gate_rooms(rooms_root: Path) -> None:
    """Removes the rooms tree best-effort without following symlinks."""

    if rooms_root.name != _ROOMS_DIR:
        return
    with gate_room_lifecycle(rooms_root.parent, create=False):
        pass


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


def _open_rooms_root(run_fd: int, *, exist_ok: bool) -> int:
    try:
        os.mkdir(_ROOMS_DIR, 0o700, dir_fd=run_fd)
    except FileExistsError:
        if not exist_ok:
            raise
    return os.open(_ROOMS_DIR, _DIR_FLAGS, dir_fd=run_fd)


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


def _remove_frame_at(parent_fd: int, name: str) -> _RemoveFrame | None:
    """Unlinks a leaf or opens and checks a directory before changing its mode."""

    try:
        entry = os.lstat(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(entry.st_mode):
        os.unlink(name, dir_fd=parent_fd)
        return None
    path_fd = None
    try:
        try:
            fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
        except PermissionError as denied:
            if not (_PATH and _DIRECTORY and _NOFOLLOW):
                raise
            path_fd = os.open(name, _ANCESTOR_FLAGS, dir_fd=parent_fd)
            if not os.path.samestat(entry, os.fstat(path_fd)):
                raise OSError("gate room entry replaced during cleanup") from denied
            # fchmod cannot use an O_PATH fd. Use its procfs link to chmod the
            # pinned inode even if the directory entry is replaced.
            fd_path = f"/proc/self/fd/{path_fd}"
            if not os.path.samestat(entry, os.stat(fd_path)):
                raise OSError("gate room descriptor unavailable through procfs") from denied
            os.chmod(fd_path, 0o700)
            fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
        try:
            if not os.path.samestat(entry, os.fstat(fd)):
                raise OSError("gate room entry replaced during cleanup")
            return _remove_frame(fd, parent_fd, name)
        except BaseException:
            os.close(fd)
            raise
    finally:
        if path_fd is not None:
            os.close(path_fd)


def _remove_frame(fd: int, parent_fd: int, name: str) -> _RemoveFrame:
    os.fchmod(fd, 0o700)
    return _RemoveFrame(fd, parent_fd, name, os.listdir(fd))


def _remove_open_tree(root: _RemoveFrame) -> None:
    stack = [root]
    try:
        while stack:
            frame = stack[-1]
            if frame.index < len(frame.names):
                child_name = frame.names[frame.index]
                frame.index += 1
                child = _remove_frame_at(frame.fd, child_name)
                if child is not None:
                    stack.append(child)
                continue
            # The opened tree may have been detached; never remove its replacement.
            try:
                if _directory_entry_matches(frame.parent_fd, frame.name, frame.fd):
                    os.rmdir(frame.name, dir_fd=frame.parent_fd)
            except FileNotFoundError:
                pass
            stack.pop()
            if frame is not root:
                os.close(frame.fd)
    finally:
        for frame in reversed(stack[1:]):
            os.close(frame.fd)


def _remove_tree_at(parent_fd: int, name: str) -> None:
    root = _remove_frame_at(parent_fd, name)
    if root is not None:
        try:
            _remove_open_tree(root)
        finally:
            os.close(root.fd)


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
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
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
            if is_gate_snapshot_excluded(relative):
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
                if is_gate_snapshot_excluded(relative, is_directory=True):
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


def _directory_entry_matches(parent_fd: int, name: str, fd: int) -> bool:
    entry = os.lstat(name, dir_fd=parent_fd)
    return stat.S_ISDIR(entry.st_mode) and os.path.samestat(entry, os.fstat(fd))


def _open_verified_directory(path: Path, *, create: bool = False) -> int:
    if not _ROOMS_SUPPORTED or not path.is_absolute() or ".." in path.parts:
        raise ValueError("unsupported gate rooms path or filesystem")

    # Open each component without following links. O_PATH permits search-only
    # ancestors on platforms that provide it.
    components = path.parts[1:]
    chain_fds = [os.open(path.anchor, _ANCESTOR_FLAGS)]
    try:
        for component in components:
            parent_fd = chain_fds[-1]
            try:
                fd = os.open(component, _ANCESTOR_FLAGS, dir_fd=parent_fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(component, dir_fd=parent_fd)
                except FileExistsError:
                    pass
                fd = os.open(component, _ANCESTOR_FLAGS, dir_fd=parent_fd)
            chain_fds.append(fd)

        # A descriptor can still point into an ancestor detached during the
        # walk. Recheck each link in its opened parent, ending at the anchor.
        for index in reversed(range(len(components))):
            if not _directory_entry_matches(
                chain_fds[index], components[index], chain_fds[index + 1]
            ):
                raise ValueError("gate rooms path replaced")
        return chain_fds.pop()
    finally:
        for fd in reversed(chain_fds):
            os.close(fd)


def _verify_rooms_root(rooms_root: Path, root_fd: int) -> None:
    reopened_fd = _open_verified_directory(rooms_root)
    try:
        if not _same_directory(root_fd, reopened_fd):
            raise ValueError("gate rooms root replaced")
    finally:
        os.close(reopened_fd)


class GateRooms:
    """Keeps the verified run directory and its rooms root pinned for one run."""

    def __init__(self, run_dir: Path, run_fd: int) -> None:
        self.run_dir = run_dir
        self.run_fd = run_fd
        self.root_fd: int | None = None

    def prepare(self, workspace: Path, snapshot: GateSourceSnapshot, room: Path) -> bool:
        parsed = _validate_room_path(room)
        if parsed is None or parsed[0] != self.run_dir / _ROOMS_DIR or not snapshot.cacheable:
            return False
        tree = _validate_manifest(snapshot.manifest)
        if tree is None:
            return False
        if self.root_fd is None:
            try:
                self.root_fd = _open_rooms_root(self.run_fd, exist_ok=False)
            except OSError, NotImplementedError:
                return False
        return _prepare_gate_room(workspace, snapshot, tree, *parsed, self.root_fd)

    def cleanup(self) -> None:
        if self.root_fd is None:
            return
        try:
            _remove_open_tree(_remove_frame(self.root_fd, self.run_fd, _ROOMS_DIR))
        except OSError, NotImplementedError:
            pass
        finally:
            os.close(self.root_fd)


@contextmanager
def gate_room_lifecycle(run_dir: Path, *, create: bool = True) -> Generator[GateRooms | None]:
    """Clears stale rooms and owns any new rooms until the worker group stops."""

    try:
        run_fd = _open_verified_directory(run_dir, create=create)
    except OSError, ValueError, NotImplementedError:
        yield None
        return
    rooms = GateRooms(run_dir, run_fd)
    try:
        try:
            _remove_tree_at(run_fd, _ROOMS_DIR)
        except OSError, NotImplementedError:
            yield None
        else:
            yield rooms
    finally:
        try:
            rooms.cleanup()
        finally:
            os.close(run_fd)


def prepare_gate_room(workspace: Path, snapshot: GateSourceSnapshot, room: Path) -> bool:
    """Builds and verifies a single room, leaving it in place on success."""

    parsed = _validate_room_path(room)
    if parsed is None or not snapshot.cacheable:
        return False
    tree = _validate_manifest(snapshot.manifest)
    if tree is None:
        return False
    try:
        run_fd = _open_verified_directory(parsed[0].parent, create=True)
        try:
            root_fd = _open_rooms_root(run_fd, exist_ok=True)
            try:
                return _prepare_gate_room(workspace, snapshot, tree, *parsed, root_fd)
            finally:
                os.close(root_fd)
        finally:
            os.close(run_fd)
    except OSError, ValueError, NotImplementedError:
        return False


def _prepare_gate_room(
    workspace: Path,
    snapshot: GateSourceSnapshot,
    tree: _ManifestDir,
    rooms_root: Path,
    gate_name: str,
    room_name: str,
    root_fd: int,
) -> bool:
    build = _RoomCreation(root_fd, gate_name, room_name)
    try:
        _verify_rooms_root(rooms_root, root_fd)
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
    "GateRooms",
    "gate_room_lifecycle",
    "gate_room_path",
    "prepare_gate_room",
    "remove_gate_rooms",
]
