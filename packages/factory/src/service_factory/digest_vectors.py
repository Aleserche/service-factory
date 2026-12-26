"""Golden canonical digest vector verification for service fixtures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_harness.digests import canonical_sha256

from service_factory.golden_path.manifest import (
    load_template_manifest,
    template_manifest_digest,
)
from service_factory.spec.deterministic import run_deterministic_validation

_MANIFEST_FIXTURE = "packages/factory/src/service_factory/golden_path/template_manifest.json"


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _vectors_files(vectors_root: Path | None, project_root: Path) -> list[Path]:
    """Discovers every JSON vector document without hardcoding fixture names."""

    if vectors_root is None:
        directory = project_root / "contracts" / "digest-vectors"
        files = sorted(path for path in directory.glob("*.json") if path.is_file())
        if not files:
            raise ValueError(f"no digest vector documents found: {directory}")
        return files
    root = Path(vectors_root)
    if root.is_file():
        return [root]
    candidates = [root, root / "contracts" / "digest-vectors"]
    for candidate in candidates:
        if candidate.is_dir():
            files = sorted(path for path in candidate.glob("*.json") if path.is_file())
            if files:
                return files
    raise ValueError(f"no digest vector documents found: {root}")


def _load_json_fixture(project_root: Path, fixture: str) -> Any:
    path_part, _, fragment = fixture.partition("#")
    value = json.loads((project_root / path_part).read_text(encoding="utf-8"))
    if fragment:
        for segment in fragment.split("."):
            if not isinstance(value, dict) or segment not in value:
                raise ValueError(f"fixture fragment not found: {fixture}")
            value = value[segment]
    return value


def _compute_vector(
    name: str,
    fixture: str,
    *,
    project_root: Path,
) -> str:
    manifest_path = project_root / _MANIFEST_FIXTURE
    manifest = load_template_manifest(manifest_path) if manifest_path.is_file() else None
    if name == "spec_digest":
        result = run_deterministic_validation(project_root / fixture, manifest)
        return result.spec_digest
    if name == "plan_digest":
        return canonical_sha256(_load_json_fixture(project_root, fixture))
    if name == "dod_digest":
        return canonical_sha256(_load_json_fixture(project_root, fixture))
    if name == "template_manifest_digest":
        loaded = load_template_manifest(project_root / fixture)
        return template_manifest_digest(loaded)
    raise ValueError(f"unknown digest vector: {name}")


def _verify_document(
    vector_file: Path,
    *,
    project_root: Path,
) -> dict[str, str]:
    document = json.loads(vector_file.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema_version") != "1":
        raise ValueError(
            f"{vector_file.name}: digest vectors document must have schema_version '1'"
        )
    vectors = document.get("vectors")
    if not isinstance(vectors, list) or not vectors:
        raise ValueError(f"{vector_file.name}: vectors must be a non-empty list")
    results: dict[str, str] = {}
    mismatches: list[str] = []
    for vector in vectors:
        if not isinstance(vector, dict):
            raise ValueError(f"{vector_file.name}: digest vector entries must be objects")
        name = vector.get("name")
        fixture = vector.get("fixture")
        expected = vector.get("digest")
        if not all(isinstance(item, str) and item for item in (name, fixture, expected)):
            raise ValueError(
                f"{vector_file.name}: digest vector entries require name, fixture and digest"
            )
        if name in results:
            raise ValueError(f"{vector_file.name}: duplicate vector name {name}")
        actual = _compute_vector(name, fixture, project_root=project_root)
        results[name] = actual
        if actual != expected:
            mismatches.append(f"{name}: expected {expected}, actual {actual}")
    if mismatches:
        raise ValueError(
            f"{vector_file.name}: golden digest vector drift: " + "; ".join(mismatches)
        )
    return results


def verify_golden_digest_vectors(
    vectors_root: Path | None = None,
    project_root: Path | None = None,
) -> dict[str, dict[str, str]]:
    """Verifies golden digest vectors in every discovered document, raising on drift."""

    root = Path(project_root) if project_root is not None else _default_project_root()
    files = _vectors_files(vectors_root, root)
    return {
        vector_file.stem: _verify_document(vector_file, project_root=root) for vector_file in files
    }


__all__ = ["verify_golden_digest_vectors"]
