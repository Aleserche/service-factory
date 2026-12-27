"""Per-gate input identity digests covering workspace, definition, env and runtime."""

from __future__ import annotations

import importlib.metadata
import platform
import sys
from pathlib import Path
from typing import Any

from factory_harness.digests import canonical_sha256
from factory_harness.version import FACTORY_VERSION

from service_factory.gates.source_manifest import GateSourceSnapshot, scan_gate_source

_INPUT_IDENTITY_SCHEMA_VERSION = "2"
_RUNTIME_PACKAGES: tuple[str, ...] = ("ruff", "ty", "pytest")


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return ""


def _runtime_identity() -> dict[str, Any]:
    return {
        "factory_version": FACTORY_VERSION,
        "python_executable": sys.executable,
        "python_version": platform.python_version(),
        "packages": {name: _package_version(name) for name in _RUNTIME_PACKAGES},
    }


def gate_input_digest(
    *,
    workspace: Path,
    gate_id: str,
    gate_definition: dict[str, Any],
    environment: dict[str, str],
    source_snapshot: GateSourceSnapshot | None = None,
) -> str:
    """Returns the prefixed canonical digest of one gate's complete input identity."""

    snapshot = source_snapshot if source_snapshot is not None else scan_gate_source(workspace)

    document: dict[str, Any] = {
        "schema_version": _INPUT_IDENTITY_SCHEMA_VERSION,
        "gate_id": gate_id,
        "source_digest": canonical_sha256(snapshot.manifest),
        "source_scan_complete": snapshot.complete,
        "gate_definition": gate_definition,
        "environment_digest": canonical_sha256(environment),
        "runtime": _runtime_identity(),
    }
    if snapshot.symlink_paths:
        document["source_symlink_paths"] = snapshot.symlink_paths
    return canonical_sha256(document)


__all__ = ["gate_input_digest"]
