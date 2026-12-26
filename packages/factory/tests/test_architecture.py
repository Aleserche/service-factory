from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
HARNESS_DIRS = (
    REPO_ROOT / "packages" / "harness" / "src",
    REPO_ROOT / "packages" / "harness" / "tests",
)


def _imports_service_factory(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    location = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules = [node.module]
        else:
            modules = []
        for module in modules:
            if module == "service_factory" or module.startswith("service_factory."):
                lineno = getattr(node, "lineno", 0)
                violations.append(f"{location}:{lineno}:{module}")
    return violations


def test_harness_never_imports_service_factory() -> None:
    violations: list[str] = []
    for directory in HARNESS_DIRS:
        for path in sorted(directory.rglob("*.py")):
            violations.extend(_imports_service_factory(path))
    assert violations == []


def test_harness_import_scanner_rejects_service_factory_import(tmp_path: Path) -> None:
    candidate = tmp_path / "bad_harness_module.py"
    candidate.write_text("from service_factory.cli import main\n", encoding="utf-8")
    violations = _imports_service_factory(candidate)
    assert len(violations) == 1
    assert violations[0].endswith(":1:service_factory.cli")
