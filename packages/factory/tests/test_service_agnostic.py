from __future__ import annotations

import ast
from pathlib import Path

from service_factory.spec.corpus import run_rejection_corpus
from service_factory.spec.deterministic import run_deterministic_validation

REPO_ROOT = Path(__file__).resolve().parents[3]
SOURCE_DIRS = (
    REPO_ROOT / "packages" / "factory" / "src" / "service_factory",
    REPO_ROOT / "packages" / "harness" / "src" / "factory_harness",
)
FIXTURE_TERMS = ("pingpong", "/ping", "pong", "pingpong.pongs.v1", "echo-chain", "/echo")


def _source_files() -> list[Path]:
    files: list[Path] = []
    for directory in SOURCE_DIRS:
        for path in sorted(directory.rglob("*")):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts:
                continue
            files.append(path)
    return files


def test_factory_core_templates_and_harness_contain_no_fixture_service_terms() -> None:
    violations: list[str] = []
    for path in _source_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        lowered = text.lower()
        for term in FIXTURE_TERMS:
            if term in lowered:
                violations.append(f"{path.relative_to(REPO_ROOT)}:{term}")
    assert violations == []


def test_factory_core_has_no_service_specific_name_branches() -> None:
    violations: list[str] = []
    for path in _source_files():
        if path.suffix != ".py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            left_names = {child.id for child in ast.walk(node.left) if isinstance(child, ast.Name)}
            left_attrs = {
                child.attr for child in ast.walk(node.left) if isinstance(child, ast.Attribute)
            }
            references_service_name = bool(
                left_names & {"service_name"}
                or left_attrs & {"service_name"}
                or any(
                    isinstance(child, ast.Attribute)
                    and child.attr == "name"
                    and isinstance(child.value, ast.Attribute)
                    and child.value.attr == "service"
                    for child in ast.walk(node.left)
                )
            )
            if not references_service_name:
                continue
            for comparator in node.comparators:
                if isinstance(comparator, ast.Constant) and isinstance(comparator.value, str):
                    violations.append(
                        f"{path.relative_to(REPO_ROOT)}:{node.lineno}: compares service name "
                        f"to {comparator.value!r}"
                    )
                if isinstance(comparator, (ast.Set, ast.List, ast.Tuple)):
                    for item in comparator.elts:
                        if isinstance(item, ast.Constant) and isinstance(item.value, str):
                            violations.append(
                                f"{path.relative_to(REPO_ROOT)}:{node.lineno}: compares service "
                                f"name against {item.value!r}"
                            )
    assert violations == []


def test_out_of_golden_path_specs_are_rejected_with_unsupported_feature() -> None:
    corpus_dir = REPO_ROOT / "specs" / "corpus" / "rejections"
    for case_name in ("unsupported-capability", "openapi-security", "openapi-unsupported-method"):
        result = run_deterministic_validation(corpus_dir / case_name)
        assert result.spec is None
        assert result.errors
        assert any(error.code == "unsupported_feature" for error in result.errors), case_name
    report = run_rejection_corpus()
    assert report.all_passed
