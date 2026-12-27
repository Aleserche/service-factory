"""Workspace snapshots for verifier inputs and manual-edit reporting."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from factory_harness.digests import sha256_bytes

_VOLATILE_DIRS = frozenset(
    {
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "dist",
        "build",
        "htmlcov",
        ".factory",
    }
)
_VOLATILE_FILES = frozenset(
    {
        ".coverage",
        "coverage.xml",
        "report.json",
        "report.md",
    }
)


def is_volatile_source_path(relative_path: str) -> bool:
    """Returns whether a workspace-relative POSIX path is generated or volatile."""

    parts = relative_path.split("/")
    for component in parts[:-1]:
        if component in _VOLATILE_DIRS or component.endswith(".egg-info"):
            return True
    if parts[-1] in _VOLATILE_DIRS:
        return True
    name = parts[-1]
    if name in _VOLATILE_FILES:
        return True
    if name.endswith((".pyc", ".pyo")):
        return True
    if name.startswith("junit") and name.endswith(".xml"):
        return True
    if name.startswith("test-results") and name.endswith(".xml"):
        return True
    return False


def canonical_source_manifest(workspace: Path) -> dict[str, str]:
    """Returns the content-only manifest used for manual-edit reporting."""

    manifest: dict[str, str] = {}
    if not workspace.is_dir(follow_symlinks=False):
        return manifest
    for path in sorted(workspace.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(workspace).as_posix()
        if is_volatile_source_path(relative):
            continue
        manifest[relative] = sha256_bytes(path.read_bytes())
    return manifest


_WORKSPACE_OUTPUTS = frozenset({".factory", ".venv", ".coverage", "build", "dist", "htmlcov"})
_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})


def is_gate_snapshot_excluded(relative_path: str, *, is_directory: bool = False) -> bool:
    """Excludes top-level outputs and, for known directories, caches at any depth."""

    return relative_path in _WORKSPACE_OUTPUTS or (
        is_directory and relative_path.rsplit("/", 1)[-1] in _CACHE_DIRS
    )


@dataclass
class GateSourceSnapshot:
    manifest: dict[str, int | tuple[int, str]] = field(default_factory=dict)
    symlink_paths: list[str] = field(default_factory=list)
    complete: bool = True

    @property
    def cacheable(self) -> bool:
        return self.complete and not self.symlink_paths


def scan_gate_source(workspace: Path) -> GateSourceSnapshot:
    """Snapshots gate inputs without traversing source symlinks or generated locations."""

    snapshot = GateSourceSnapshot()
    try:
        root_mode = workspace.lstat().st_mode
    except OSError:
        snapshot.complete = False
        return snapshot
    if stat.S_ISLNK(root_mode):
        snapshot.symlink_paths.append(".")
        return snapshot
    if not stat.S_ISDIR(root_mode):
        snapshot.complete = False
        return snapshot
    snapshot.manifest["."] = stat.S_IMODE(root_mode)

    stack: list[tuple[Path, str]] = [(workspace, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = list(iterator)
        except OSError:
            snapshot.complete = False
            continue
        for entry in entries:
            relative = f"{prefix}/{entry.name}" if prefix else entry.name
            if is_gate_snapshot_excluded(relative):
                continue
            path = Path(entry.path)
            try:
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISLNK(mode):
                    snapshot.symlink_paths.append(relative)
                elif stat.S_ISDIR(mode):
                    if is_gate_snapshot_excluded(relative, is_directory=True):
                        continue
                    snapshot.manifest[relative] = stat.S_IMODE(mode)
                    stack.append((path, relative))
                elif stat.S_ISREG(mode):
                    snapshot.manifest[relative] = (
                        stat.S_IMODE(mode),
                        sha256_bytes(path.read_bytes()),
                    )
                else:
                    snapshot.complete = False
            except OSError:
                snapshot.complete = False
    snapshot.symlink_paths.sort()
    return snapshot


__all__ = [
    "GateSourceSnapshot",
    "canonical_source_manifest",
    "is_gate_snapshot_excluded",
    "is_volatile_source_path",
    "scan_gate_source",
]
