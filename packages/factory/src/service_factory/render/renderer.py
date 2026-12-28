"""Deterministic golden-path renderer: templates plus spec-derived surfaces."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from factory_harness.digests import sha256_bytes
from factory_harness.redaction import Redactor
from factory_harness.tools.policy import FileDigest, WorkspacePolicy
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from service_factory.golden_path.manifest import (
    GoldenPathManifest,
    check_template_manifest_matches_pack,
    template_manifest_digest,
)
from service_factory.planner.models import Plan
from service_factory.render.spec_surfaces import build_render_context
from service_factory.spec.models import NormalizedSpec

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "golden_path"
CONTRACT_TEST_REL = "tests/integration/test_contract.py"
RUNTIME_TEST_REL = "tests/integration/test_runtime_surfaces.py"


class RenderError(RuntimeError):
    """Raised when a golden-path workspace cannot be rendered deterministically."""


@dataclass(frozen=True)
class RenderResult:
    """Summary of one rendered service workspace."""

    workspace_root: Path
    service_name: str
    package: str
    protected_files: dict[str, str]
    writable_globs: tuple[str, ...]
    rendered_files: tuple[str, ...]


def _target_relative_path(relative_template: str, package: str, service_name: str) -> str:
    target = relative_template.removesuffix(".j2")
    target = target.replace("__package__", package).replace("__service__", service_name)
    parts = target.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise RenderError(f"invalid rendered path: {target!r}")
    return target


def _format_python_files(workspace: Path) -> None:
    python_files = sorted(
        path.relative_to(workspace).as_posix()
        for path in workspace.rglob("*.py")
        if path.is_file()
        and path not in {workspace / CONTRACT_TEST_REL, workspace / RUNTIME_TEST_REL}
    )
    if not python_files:
        return
    result = subprocess.run(
        [sys.executable, "-m", "ruff", "format", "--no-cache", "--quiet", *python_files],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RenderError(f"ruff format failed for rendered workspace: {detail}")
    cache_dir = workspace / ".ruff_cache"
    if cache_dir.exists():
        shutil.rmtree(cache_dir)


def _format_python_source(source: str) -> str:
    # Use the golden-path formatter settings without loading workspace configuration.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            "--isolated",
            "--no-cache",
            "--line-length",
            "100",
            "--target-version",
            "py314",
            "-",
        ],
        input=source,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RenderError(f"ruff format failed for factory contract test: {result.stderr.strip()}")
    return result.stdout


def _template_environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
    )


def render_contract_test_source(
    spec: NormalizedSpec, plan: Plan, manifest: GoldenPathManifest, redactor: Redactor
) -> str:
    """Render the current factory contract test without touching a run workspace."""

    context = build_render_context(spec, plan, manifest, redactor)
    template = _template_environment().get_template(f"{CONTRACT_TEST_REL}.j2")
    return _format_python_source(template.render(**context))


def render_runtime_test_source(
    spec: NormalizedSpec, plan: Plan, manifest: GoldenPathManifest, redactor: Redactor
) -> str:
    """Render the factory-owned runtime surface tests without touching a workspace."""

    context = build_render_context(spec, plan, manifest, redactor)
    template = _template_environment().get_template(f"{RUNTIME_TEST_REL}.j2")
    return _format_python_source(template.render(**context))


def _protected_hashes(workspace: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for current_root, dirnames, filenames in os.walk(workspace):
        dirnames[:] = sorted(name for name in dirnames if name != ".factory")
        current = Path(current_root)
        for filename in sorted(filenames):
            path = current / filename
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(workspace).as_posix()
            if relative == ".factory" or relative.startswith(".factory/"):
                continue
            hashes[relative] = sha256_bytes(path.read_bytes())
    return dict(sorted(hashes.items()))


def render_workspace(
    *,
    spec: NormalizedSpec,
    plan: Plan,
    manifest: GoldenPathManifest,
    run_dir: str | Path,
    redactor: Redactor | None = None,
) -> RenderResult:
    """Renders a complete protected golden-path workspace from spec and plan."""

    if not TEMPLATES_DIR.is_dir():
        raise RenderError(f"golden-path templates directory missing: {TEMPLATES_DIR}")
    drift = check_template_manifest_matches_pack(manifest=manifest, templates_dir=TEMPLATES_DIR)
    if drift:
        raise RenderError("template manifest drift: " + "; ".join(drift))
    redact = redactor or Redactor()
    service_name = spec.service_name
    package = service_name.replace("-", "_")
    workspace = Path(run_dir) / "workspace" / service_name
    if workspace.exists():
        raise RenderError(f"run workspace already exists: {workspace}")
    workspace.mkdir(parents=True, exist_ok=False)

    context = build_render_context(spec, plan, manifest, redact)
    env = _template_environment()

    template_paths = sorted(
        path for path in TEMPLATES_DIR.rglob("*") if path.is_file() and not path.is_symlink()
    )
    if not template_paths:
        raise RenderError("golden-path template pack is empty")

    rendered_files: list[str] = []
    for template_path in template_paths:
        relative_template = template_path.relative_to(TEMPLATES_DIR).as_posix()
        target_relative = _target_relative_path(relative_template, package, service_name)
        if target_relative.endswith("/entrypoints/consumer.py") and not context["consumed_events"]:
            continue
        template = env.get_template(relative_template)
        content = template.render(**context)
        if target_relative in {CONTRACT_TEST_REL, RUNTIME_TEST_REL}:
            content = _format_python_source(content)
        target = workspace / target_relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        rendered_files.append(target_relative)

    for empty_dir in (
        workspace / "src" / package / "domain",
        workspace / "src" / package / "application" / "use_cases",
        workspace / "tests" / "unit",
    ):
        empty_dir.mkdir(parents=True, exist_ok=True)

    _format_python_files(workspace)
    protected = _protected_hashes(workspace)
    writable_globs = [
        f"src/{package}/domain/**",
        f"src/{package}/application/use_cases/**",
        "tests/unit/**",
    ]
    policy = WorkspacePolicy(
        service_name=service_name,
        package=package,
        template_version=manifest.template_version,
        template_manifest_digest=template_manifest_digest(manifest),
        writable_globs=writable_globs,
        protected_files=[
            FileDigest(path=path, sha256=digest) for path, digest in protected.items()
        ],
    )
    policy_path = workspace / ".factory" / "protected_manifest.json"
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_path.write_text(
        json.dumps(policy.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    attribution_path = workspace / ".factory" / "render_attribution.json"
    attribution_path.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "files": [{"path": path, "sha256": digest} for path, digest in protected.items()],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return RenderResult(
        workspace_root=workspace,
        service_name=service_name,
        package=package,
        protected_files=protected,
        writable_globs=tuple(writable_globs),
        rendered_files=tuple(sorted(rendered_files)),
    )


__all__ = [
    "CONTRACT_TEST_REL",
    "RUNTIME_TEST_REL",
    "TEMPLATES_DIR",
    "RenderError",
    "RenderResult",
    "render_contract_test_source",
    "render_runtime_test_source",
    "render_workspace",
]
