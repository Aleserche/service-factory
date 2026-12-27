from __future__ import annotations

import ast
import copy
import importlib.util
import math
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from decimal import Inexact, localcontext
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from service_factory import ratchet
from service_factory.ratchet import (
    BOUNDARIES,
    LAYERS,
    REQUIRED_BOUNDARY_CANARIES,
    REQUIRED_BOUNDARY_ENFORCEMENT,
    REQUIRED_LESSONS,
    RatchetLedger,
    RatchetLesson,
    check_ratchet,
    compare_metric_samples,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
LEDGER_PATH = REPO_ROOT / "ratchet" / "lessons.yaml"
DOCKER_TEST_NODE = (
    "packages/factory/tests/test_build_pipeline.py::"
    "test_scripted_resume_green_for_pingpong_and_echo_chain"
)


def _load_script_module(module_name: str, file_name: str) -> Any:
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = REPO_ROOT / "scripts" / file_name
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _check_script() -> Any:
    return _load_script_module("service_factory_check_ratchet_script", "check_ratchet.py")


def _ledger_data() -> dict[str, Any]:
    loaded = yaml.safe_load(LEDGER_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _write_ledger(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _check_mutated(tmp_path: Path, mutate: Any) -> Any:
    data = copy.deepcopy(_ledger_data())
    mutate(data)
    ledger_path = tmp_path / "lessons.yaml"
    _write_ledger(ledger_path, data)
    return check_ratchet(REPO_ROOT, ledger_path=ledger_path)


def _set_duplicate_id(data: dict[str, Any]) -> None:
    data["lessons"][1]["id"] = data["lessons"][0]["id"]


def _set_duplicate_failure_class(data: dict[str, Any]) -> None:
    data["lessons"][1]["failure_class"] = data["lessons"][0]["failure_class"]


def _set_unknown_layer(data: dict[str, Any]) -> None:
    data["lessons"][0]["layer"] = "prompts"


def _set_unknown_boundary(data: dict[str, Any]) -> None:
    data["lessons"][0]["boundary"] = "release"


def _set_multiline_rule(data: dict[str, Any]) -> None:
    data["lessons"][0]["rule"] = "First line\nSecond line"


def _set_overlong_rule(data: dict[str, Any]) -> None:
    data["lessons"][0]["rule"] = "x" * 241


def _set_unknown_fixture(data: dict[str, Any]) -> None:
    data["lessons"][0]["fixtures"] = ["not-declared"]


def _set_missing_enforcement_attr(data: dict[str, Any]) -> None:
    data["lessons"][0]["enforced_by"].append("service_factory.gates.runner:not_a_real_symbol")


def _set_non_production_module(data: dict[str, Any]) -> None:
    data["lessons"][0]["enforced_by"] = ["os.path:join"]


def _set_unimportable_module(data: dict[str, Any]) -> None:
    data["lessons"][0]["enforced_by"] = ["service_factory.does_not_exist:thing"]


def _set_missing_regression_file(data: dict[str, Any]) -> None:
    data["lessons"][0]["regression"] = ["packages/factory/tests/test_missing_file.py::test_absent"]


def _set_missing_regression_function(data: dict[str, Any]) -> None:
    data["lessons"][0]["regression"] = [
        "packages/factory/tests/test_approvals.py::test_missing_function_xyz"
    ]


def _set_docker_regression(data: dict[str, Any]) -> None:
    data["lessons"][0]["regression"] = [DOCKER_TEST_NODE]


def _drop_loop_layer(data: dict[str, Any]) -> None:
    data["lessons"] = [lesson for lesson in data["lessons"] if lesson["layer"] != "loop"]


def _drop_required_lesson(data: dict[str, Any]) -> None:
    data["lessons"] = [
        lesson for lesson in data["lessons"] if lesson["id"] != "repeat-verifier-failure-stops"
    ]


def _reclassify_required_lesson_layer(data: dict[str, Any]) -> None:
    for lesson in data["lessons"]:
        if lesson["id"] == "repeat-verifier-failure-stops":
            lesson["layer"] = "graph"


def _reclassify_required_lesson_failure_class(data: dict[str, Any]) -> None:
    for lesson in data["lessons"]:
        if lesson["id"] == "repeat-verifier-failure-stops":
            lesson["failure_class"] = "renamed-failure-class"


def _drop_boundary_canary(data: dict[str, Any]) -> None:
    canary = (
        "packages/factory/tests/test_contract_gate.py::"
        "test_g5_does_not_count_skipped_exact_node_with_passing_bystander"
    )
    for lesson in data["lessons"]:
        lesson["regression"] = [node for node in lesson["regression"] if node != canary]


def _drop_boundary_enforcement(data: dict[str, Any]) -> None:
    symbol = "service_factory.gates.isolation:gate_room_lifecycle"
    for lesson in data["lessons"]:
        lesson["enforced_by"] = [item for item in lesson["enforced_by"] if item != symbol]


def test_real_ledger_passes_and_is_read_only() -> None:
    before = LEDGER_PATH.read_bytes()

    report = check_ratchet(REPO_ROOT)

    assert report.ok, report.findings
    assert report.findings == ()
    assert LEDGER_PATH.read_bytes() == before
    assert report.lesson_count >= 18
    minimums = {"harness": 4, "harness_memory": 4, "loop": 6, "graph": 4}
    assert set(report.layer_counts) == set(LAYERS)
    for layer, minimum in minimums.items():
        assert report.layer_counts[layer] >= minimum
    assert set(report.boundary_counts) == set(BOUNDARIES)
    for boundary in BOUNDARIES:
        assert report.boundary_counts[boundary] >= 1
    assert report.fixtures == ("echo-chain", "fault-suite", "pingpong")
    assert report.regression_nodes == tuple(sorted(set(report.regression_nodes)))
    for boundary in BOUNDARIES:
        for node in REQUIRED_BOUNDARY_CANARIES[boundary]:
            assert node in report.regression_nodes
        assert REQUIRED_BOUNDARY_ENFORCEMENT[boundary]
    payload = report.to_dict()
    assert payload["ok"] is True
    assert payload["lesson_count"] == report.lesson_count
    assert payload["fixtures"] == list(report.fixtures)


@pytest.mark.parametrize(
    ("source", "key", "location"),
    [
        ('schema_version: "1"\nschema_version: "1"\n', "schema_version", "line 2, column 1"),
        ("lessons:\n  - id: first\n    id: second\n", "id", "line 3, column 5"),
        ("lessons:\n  - <<: {id: first, id: second}\n", "id", "line 2, column 21"),
        ("lessons:\n  - &key id: first\n    *key: second\n", "id", "line 3, column 5"),
    ],
)
def test_duplicate_yaml_keys_are_rejected(
    tmp_path: Path, source: str, key: str, location: str
) -> None:
    ledger = tmp_path / "lessons.yaml"
    ledger.write_text(source, encoding="utf-8")

    report = check_ratchet(tmp_path, ledger)

    assert not report.ok
    assert len(report.findings) == 1
    assert "ledger YAML is invalid" in report.findings[0]
    assert f"duplicate key {key!r}" in report.findings[0]
    assert location in report.findings[0]


def test_yaml_merge_can_override_inherited_keys(tmp_path: Path) -> None:
    ledger = tmp_path / "lessons.yaml"
    ledger.write_text('<<: {schema_version: "2"}\nschema_version: "1"\n', encoding="utf-8")

    report = check_ratchet(tmp_path, ledger)

    assert not report.ok  # The fixture omits required lessons and held-out fixtures.
    assert not any(
        "YAML is invalid" in finding or "schema_version" in finding for finding in report.findings
    ), report.findings


def test_models_are_strict_and_require_schema_version_one() -> None:
    data = _ledger_data()
    ledger = RatchetLedger.model_validate(data)
    assert ledger.schema_version == "1"
    assert len(ledger.lessons) == len(data["lessons"])
    assert all(isinstance(lesson, RatchetLesson) for lesson in ledger.lessons)

    with pytest.raises(ValidationError):
        RatchetLedger.model_validate({**data, "extra": "not-allowed"})
    with pytest.raises(ValidationError):
        RatchetLedger.model_validate({**data, "schema_version": "2"})

    lesson_data = copy.deepcopy(data["lessons"][0])
    lesson_data["extra"] = True
    with pytest.raises(ValidationError):
        RatchetLesson.model_validate(lesson_data)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.update({"held_out": []}),
        lambda payload: payload.update({"held_out": ["NOT A SLUG"]}),
        lambda payload: payload.update({"held_out": ["pingpong", "pingpong"]}),
        lambda payload: payload.update({"lessons": []}),
    ],
)
def test_ledger_model_rejects_empty_or_invalid_collections(mutate: Any) -> None:
    data = _ledger_data()
    mutate(data)

    with pytest.raises(ValidationError):
        RatchetLedger.model_validate(data)


def test_required_constants_cover_all_layers_and_boundaries() -> None:
    assert set(REQUIRED_LESSONS) >= {
        "protected-files-read-only",
        "gate-environment-allowlist",
        "gate-room-descriptor-containment",
        "unsupported-fs-serial-fallback",
        "resume-skips-completed-builder",
        "pending-tool-reconciliation",
        "gate-reuse-input-identity",
        "evidence-atomic-before-row",
        "factory-contract-test-required",
        "repeat-verifier-failure-stops",
        "malformed-junit-fails-closed",
        "room-paths-normalized-before-redaction",
        "manual-edit-attribution-truthful",
        "symlinked-workspace-root-manual-edits",
        "parallel-gate-isolation-and-fallback",
        "parallel-evidence-order-durable",
        "approval-digest-and-scope-bound",
        "approval-metadata-redaction",
    }
    assert set(REQUIRED_BOUNDARY_CANARIES) == set(BOUNDARIES)
    assert set(REQUIRED_BOUNDARY_ENFORCEMENT) == set(BOUNDARIES)


@pytest.mark.parametrize(
    ("mutate", "needles"),
    [
        (_set_duplicate_id, ("duplicate lesson id",)),
        (_set_duplicate_failure_class, ("duplicate failure_class",)),
        (_set_unknown_layer, ("unknown layer", "prompts")),
        (_set_unknown_boundary, ("unknown boundary", "release")),
        (_set_multiline_rule, ("single-line", "rule")),
        (_set_overlong_rule, ("240", "rule")),
        (_set_unknown_fixture, ("unknown fixture", "not-declared")),
        (_set_missing_enforcement_attr, ("enforcement", "not_a_real_symbol")),
        (_set_non_production_module, ("non-production", "os.path:join")),
        (_set_unimportable_module, ("enforcement", "import")),
        (_set_missing_regression_file, ("regression", "file not found")),
        (_set_missing_regression_function, ("regression", "function not found")),
        (_set_docker_regression, ("docker", DOCKER_TEST_NODE)),
        (_drop_loop_layer, ("layer", "loop")),
        (_drop_required_lesson, ("required lesson", "repeat-verifier-failure-stops")),
        (
            _reclassify_required_lesson_layer,
            ("required lesson", "repeat-verifier-failure-stops", "layer"),
        ),
        (
            _reclassify_required_lesson_failure_class,
            ("required lesson", "repeat-verifier-failure-stops", "failure_class"),
        ),
        (_drop_boundary_canary, ("boundary verifier", "canary")),
        (_drop_boundary_enforcement, ("boundary verifier", "enforcement")),
    ],
)
def test_ledger_mutations_produce_findings(
    tmp_path: Path,
    mutate: Any,
    needles: tuple[str, ...],
) -> None:
    report = _check_mutated(tmp_path, mutate)

    assert not report.ok
    joined = "\n".join(report.findings)
    for needle in needles:
        assert needle in joined, (needle, joined)


def test_enforcement_import_exception_is_a_finding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import service_factory.ratchet as ratchet

    def boom(name: str) -> Any:
        raise RuntimeError(f"import crashed for {name}")

    monkeypatch.setattr(ratchet.importlib, "import_module", boom)

    report = _check_mutated(tmp_path, lambda data: None)

    assert not report.ok
    joined = "\n".join(report.findings)
    assert "enforcement" in joined
    assert "import crashed" in joined


def test_checkout_cannot_use_enforcement_from_another_checkout(tmp_path: Path) -> None:
    _write_ledger(tmp_path / "ratchet" / "lessons.yaml", _ledger_data())
    for path in {node.split("::")[0] for node in check_ratchet(REPO_ROOT).regression_nodes}:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / path, target)

    report = check_ratchet(tmp_path)

    assert not report.ok
    assert any("enforcement" in finding and "outside" in finding for finding in report.findings)


def _node_findings_for_source(
    tmp_path: Path,
    source: str,
    node_name: str,
) -> list[str]:
    tests_dir = tmp_path / "packages" / "factory" / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    (tests_dir / "test_bad.py").write_text(source, encoding="utf-8")
    node = f"packages/factory/tests/test_bad.py::{node_name}"
    data = copy.deepcopy(_ledger_data())
    data["lessons"][0]["regression"] = [node]
    _write_ledger(tmp_path / "ratchet" / "lessons.yaml", data)
    report = check_ratchet(tmp_path)
    assert not report.ok
    return [finding for finding in report.findings if f"test_bad.py::{node_name}" in finding]


@pytest.mark.parametrize(
    ("source", "node_name", "expected"),
    [
        (
            "import pytest\n\n\n"
            "@pytest.mark.skip(reason='skipped')\n"
            "def test_skip_decorated():\n"
            "    assert True\n",
            "test_skip_decorated",
            "skip decorator",
        ),
        (
            "import pytest\n\n\n"
            "@pytest.mark.xfail(reason='expected')\n"
            "def test_xfail_decorated():\n"
            "    assert False\n",
            "test_xfail_decorated",
            "xfail decorator",
        ),
        (
            "import pytest\n\n\ndef test_calls_pytest_skip():\n    pytest.skip('runtime skip')\n",
            "test_calls_pytest_skip",
            "calls pytest.skip",
        ),
    ],
)
def test_skip_and_xfail_regression_nodes_are_rejected(
    tmp_path: Path,
    source: str,
    node_name: str,
    expected: str,
) -> None:
    findings = _node_findings_for_source(tmp_path, source, node_name)

    assert any(expected in finding for finding in findings), findings


def test_from_pytest_import_skip_alias_is_rejected(tmp_path: Path) -> None:
    source = "from pytest import skip\n\n\ndef test_aliased_skip():\n    skip('nope')\n"

    findings = _node_findings_for_source(tmp_path, source, "test_aliased_skip")

    assert any("calls pytest.skip" in finding for finding in findings), findings


def test_from_pytest_import_mark_alias_decorator_is_rejected(tmp_path: Path) -> None:
    source = (
        "from pytest import mark\n\n\n"
        "@mark.xfail(reason='expected')\n"
        "def test_mark_alias_xfail():\n"
        "    assert False\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_mark_alias_xfail")

    assert any("xfail" in finding and "decorator" in finding for finding in findings), findings


def test_renamed_pytest_import_aliases_are_rejected(tmp_path: Path) -> None:
    source = (
        "from pytest import mark as pytest_mark\n"
        "from pytest import skip as skip_fn\n\n\n"
        "@pytest_mark.xfail(reason='expected')\n"
        "def test_renamed_mark_alias():\n"
        "    skip_fn('nope')\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_renamed_mark_alias")

    assert any("xfail" in finding and "decorator" in finding for finding in findings), findings
    assert any("calls pytest.skip" in finding for finding in findings), findings


def test_pytest_param_marks_docker_is_rejected(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n\n"
        "@pytest.mark.parametrize(\n"
        "    'value',\n"
        "    [pytest.param(1, marks=pytest.mark.docker), pytest.param(2)],\n"
        ")\n"
        "def test_param_marks_docker(value):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_param_marks_docker")

    assert any("docker" in finding and "mark" in finding for finding in findings), findings


def test_class_body_pytest_skip_is_rejected(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n\n"
        "def helper():\n"
        "    from pytest import mark as pytest\n"
        "    return pytest\n\n\n"
        "class TestGroup:\n"
        "    pytest.skip('class body skip')\n\n\n"
        "def test_after_class_skip():\n"
        "    assert True\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_after_class_skip")

    assert any("calls pytest.skip" in finding for finding in findings), findings


@pytest.mark.parametrize(
    ("initial_binding", "later_binding"),
    [
        ("import pytest as p\n", "    from pytest import mark as p\n"),
        ("import pytest as p\n", "from pytest import mark as p\n"),
        ("import pytest as p\n", "    p = p.mark\n"),
        ("import pytest\np = pytest\n", "    from pytest import mark as p\n"),
    ],
)
def test_class_body_skip_uses_binding_at_call_site(
    tmp_path: Path, initial_binding: str, later_binding: str
) -> None:
    source = (
        f"{initial_binding}"
        "class TestGroup:\n"
        "    p.skip('class body skip')\n"
        f"{later_binding}"
        "\ndef test_after_class_skip():\n"
        "    assert True\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_after_class_skip")

    line = initial_binding.count("\n") + 2
    assert any(f"calls pytest.skip at line {line}" in finding for finding in findings), findings


def test_class_body_mark_shadowing_applies_to_later_calls(tmp_path: Path) -> None:
    source = (
        "import pytest as p\n"
        "class TestGroup:\n"
        "    p.skip('class body skip')\n"
        "    p = p.mark\n"
        "    p.skip(reason='build a marker without skipping')\n\n"
        "def test_after_class():\n"
        "    assert True\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_after_class")

    assert len([finding for finding in findings if "calls pytest.skip" in finding]) == 1
    assert any("calls pytest.skip at line 3" in finding for finding in findings), findings


@pytest.mark.parametrize(
    "conditional_binding",
    [
        "    if False:\n        p = None\n",
        "    if False:\n        from pytest import mark as p\n",
        "if False:\n    p = None\n",
        "if False:\n    from pytest import mark as p\n",
        "if condition:\n    p = None\n",
        "    if condition:\n        p = None\n",
    ],
)
def test_conditional_binding_does_not_hide_class_body_skip(
    tmp_path: Path, conditional_binding: str
) -> None:
    if conditional_binding.startswith(" "):
        class_body = f"class TestGroup:\n{conditional_binding}"
    else:
        class_body = f"{conditional_binding}class TestGroup:\n"
    source = (
        "import pytest as p\n"
        f"{class_body}"
        "    p.skip('class body skip')\n\n"
        "def test_node():\n"
        "    assert True\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_node")

    assert any("calls pytest.skip at line 5" in finding for finding in findings), findings


@pytest.mark.parametrize(
    "class_body",
    [
        "class TestGroup:\n    if True:\n        import pytest as p\n",
        "if 'enabled':\n    import pytest as p\nclass TestGroup:\n",
    ],
)
def test_truthy_conditional_import_is_visible_to_class_body(
    tmp_path: Path, class_body: str
) -> None:
    source = f"{class_body}    p.skip('class body skip')\n\ndef test_node():\n    pass\n"

    findings = _node_findings_for_source(tmp_path, source, "test_node")

    assert any("calls pytest.skip at line 4" in finding for finding in findings), findings


@pytest.mark.parametrize(
    ("initial_binding", "final_binding"),
    [
        ("", "import pytest as p\n"),
        ("import pytest\n", "p = pytest\n"),
        ("from pytest import mark as p\n", "import pytest as p\n"),
        ("", "import pytest as p\nif False:\n    p = None\n"),
    ],
)
def test_function_body_uses_final_module_alias(
    tmp_path: Path, initial_binding: str, final_binding: str
) -> None:
    source = f"{initial_binding}def test_node():\n    p.skip('runtime skip')\n\n{final_binding}"

    findings = _node_findings_for_source(tmp_path, source, "test_node")

    assert any("calls pytest.skip" in finding for finding in findings), findings


@pytest.mark.parametrize(
    "local_binding",
    [
        "    from pytest import mark as p\n",
        "    p = pt.mark\n",
    ],
)
def test_local_function_binding_shadows_final_module_alias(
    tmp_path: Path, local_binding: str
) -> None:
    source = (
        "import pytest as pt\n"
        "def test_node():\n"
        f"{local_binding}"
        "    p.skip(reason='build a marker without skipping')\n\n"
        "import pytest as p\n"
    )

    assert _node_findings_for_source(tmp_path, source, "test_node") == []


def test_function_parameter_shadows_final_module_alias(tmp_path: Path) -> None:
    source = "def test_node(p):\n    p.skip()\n\nimport pytest as p\n"

    assert _node_findings_for_source(tmp_path, source, "test_node") == []


@pytest.mark.parametrize(("declaration", "expected"), [("    global p\n", True), ("", False)])
def test_function_global_declaration_uses_final_module_alias(
    tmp_path: Path, declaration: str, expected: bool
) -> None:
    source = (
        "def test_node():\n"
        f"{declaration}"
        "    p.skip('runtime skip')\n"
        "    p = None\n\n"
        "import pytest as p\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_node")

    assert any("calls pytest.skip" in finding for finding in findings) == expected, findings


def test_decorator_and_function_body_use_different_module_bindings(tmp_path: Path) -> None:
    source = (
        "from pytest import mark as p\n"
        "@p.docker\n"
        "def test_node():\n"
        "    p.skip('runtime skip')\n\n"
        "import pytest as p\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_node")

    assert any("marked docker" in finding for finding in findings), findings
    assert any("calls pytest.skip at line 4" in finding for finding in findings), findings


def test_function_body_does_not_use_replaced_module_alias(tmp_path: Path) -> None:
    source = (
        "import pytest as p\n"
        "def test_node():\n"
        "    p.skip(reason='build a marker without skipping')\n\n"
        "from pytest import mark as p\n"
    )

    assert _node_findings_for_source(tmp_path, source, "test_node") == []


def test_function_default_pytest_xfail_is_rejected(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n\n"
        "def test_default_xfail(value=pytest.xfail('expected')):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_default_xfail")

    assert any("calls pytest.xfail" in finding for finding in findings), findings


@pytest.mark.parametrize(
    "other_definition",
    [
        "def test_other():\n    pytest.skip('runtime skip')",
        "async def test_other():\n    pytest.skip('runtime skip')",
        "def test_other():\n    def nested():\n        pytest.skip('runtime skip')\n    nested()",
        "def test_other():\n    class Nested:\n        pytest.skip('runtime skip')",
    ],
)
def test_runtime_skip_only_invalidates_its_own_node(tmp_path: Path, other_definition: str) -> None:
    source = f"import pytest\n{other_definition}\n\ndef test_target():\n    pass\n"

    assert _node_findings_for_source(tmp_path, source, "test_target") == []
    findings = _node_findings_for_source(tmp_path, source, "test_other")
    assert any("calls pytest.skip" in finding for finding in findings), findings


@pytest.mark.parametrize(
    "import_time_call",
    [
        "pytest.xfail('at import')",
        "class TestGroup:\n    pytest.xfail('at import')",
        "def test_other(value=pytest.xfail('at import')):\n    pass",
        "@pytest.xfail('at import')\ndef test_other():\n    pass",
    ],
)
def test_import_time_xfail_invalidates_unrelated_node(
    tmp_path: Path, import_time_call: str
) -> None:
    source = f"import pytest\n{import_time_call}\n\ndef test_target():\n    pass\n"

    findings = _node_findings_for_source(tmp_path, source, "test_target")

    assert any("calls pytest.xfail" in finding for finding in findings), findings


def test_class_test_method_skip_does_not_invalidate_same_named_top_level_node(
    tmp_path: Path,
) -> None:
    source = (
        "import pytest\n"
        "class TestGroup:\n"
        "    def test_target(self):\n"
        "        pytest.skip('method skip')\n"
        "def test_target():\n"
        "    pass\n"
    )

    assert _node_findings_for_source(tmp_path, source, "test_target") == []


def test_conditional_test_skip_only_invalidates_its_own_node(tmp_path: Path) -> None:
    source = (
        "import pytest\n"
        "if True:\n"
        "    def test_other():\n"
        "        pytest.skip('conditional test skip')\n"
        "def test_target():\n"
        "    pass\n"
    )

    assert _node_findings_for_source(tmp_path, source, "test_target") == []
    findings = _node_findings_for_source(tmp_path, source, "test_other")
    assert len(findings) == 1 and "calls pytest.skip at line 4" in findings[0], findings


@pytest.mark.parametrize(
    ("before_test", "test_body"),
    [
        ("if True:\n    import pytest as p\nelse:\n    p.skip('dead branch')\n", "    pass\n"),
        ("import pytest as p\nif False:\n    p.skip('dead branch')\n", "    pass\n"),
        ("import pytest as p\n", "    if False:\n        p.skip('dead branch')\n"),
    ],
)
def test_statically_dead_branch_does_not_report_skip(
    tmp_path: Path, before_test: str, test_body: str
) -> None:
    source = f"{before_test}def test_target():\n{test_body}"

    assert _node_findings_for_source(tmp_path, source, "test_target") == []


def test_dead_branch_cannot_replace_live_function_alias(tmp_path: Path) -> None:
    source = (
        "def test_target():\n"
        "    if True:\n"
        "        import pytest as p\n"
        "    else:\n"
        "        p = None\n"
        "    p.skip('runtime skip')\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_target")

    assert len(findings) == 1 and "calls pytest.skip at line 6" in findings[0], findings


def test_assignment_in_dead_branch_still_declares_local_name(tmp_path: Path) -> None:
    source = (
        "import pytest as p\n"
        "def test_target():\n"
        "    if False:\n"
        "        p = None\n"
        "    p.skip('unbound local')\n"
    )

    assert _node_findings_for_source(tmp_path, source, "test_target") == []


def test_unknown_condition_traverses_both_branches(tmp_path: Path) -> None:
    source = (
        "import pytest\n"
        "if condition():\n"
        "    pytest.skip('first branch')\n"
        "else:\n"
        "    pytest.xfail('second branch')\n"
        "def test_target():\n"
        "    pass\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_target")

    assert len(findings) == 2, findings
    assert any("calls pytest.skip at line 3" in finding for finding in findings), findings
    assert any("calls pytest.xfail at line 5" in finding for finding in findings), findings


def test_pytest_param_unpacked_literal_marks_docker_is_rejected(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n\n"
        "@pytest.mark.parametrize(\n"
        "    'value',\n"
        "    [pytest.param(1, **{'marks': pytest.mark.docker}), pytest.param(2)],\n"
        ")\n"
        "def test_unpacked_marks_docker(value):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_unpacked_marks_docker")

    assert any("docker" in finding and "mark" in finding for finding in findings), findings


def test_aliased_pytest_param_unpacked_literal_marks_docker_is_rejected(
    tmp_path: Path,
) -> None:
    source = (
        "import pytest as pt\n"
        "from pytest import mark as m\n\n\n"
        "@pt.mark.parametrize(\n"
        "    'value',\n"
        "    [pt.param(1, **{'marks': m.docker})],\n"
        ")\n"
        "def test_aliased_unpacked_marks_docker(value):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(
        tmp_path,
        source,
        "test_aliased_unpacked_marks_docker",
    )

    assert any("docker" in finding and "mark" in finding for finding in findings), findings


@pytest.mark.parametrize(
    ("imports", "parametrizer", "param", "mark"),
    [
        ("import pytest\n", "pytest.mark", "pytest.param", "pytest.mark"),
        (
            "import pytest as pt\nfrom pytest import mark as m\nfrom pytest import param as p\n",
            "pt.mark",
            "p",
            "m",
        ),
    ],
)
def test_pytest_param_nested_literal_marks_docker_is_rejected(
    tmp_path: Path, imports: str, parametrizer: str, param: str, mark: str
) -> None:
    options = "{**{**{'marks': " + mark + ".docker}}}"
    source = (
        f"{imports}"
        f"@{parametrizer}.parametrize('value', [{param}(1, **{options})])\n"
        "def test_nested_marks(value):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_nested_marks")

    assert any("forbidden docker mark" in finding for finding in findings), findings


@pytest.mark.parametrize(
    ("options", "docker_marked"),
    [
        ("{'marks': pytest.mark.docker, 'marks': ()}", False),
        ("{'marks': (), 'marks': pytest.mark.docker}", True),
        ("{**{'marks': pytest.mark.docker}, 'marks': ()}", False),
        ("{'marks': pytest.mark.docker, **{'marks': ()}}", False),
        ("{'marks': (), **{'marks': pytest.mark.docker}}", True),
        ("{**{'marks': pytest.mark.docker, 'marks': ()}}", False),
        ("{**EXTRA, 'marks': pytest.mark.docker}", True),
        ("{**EXTRA, 'marks': ()}", False),
    ],
)
def test_pytest_param_literal_marks_use_last_value(
    tmp_path: Path, options: str, docker_marked: bool
) -> None:
    source = (
        "import pytest\n"
        "EXTRA = {}\n"
        f"@pytest.mark.parametrize('value', [pytest.param(1, **{options})])\n"
        "def test_effective_marks(value):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_effective_marks")

    if docker_marked:
        assert any("forbidden docker mark" in finding for finding in findings), findings
    else:
        assert findings == []


@pytest.mark.parametrize("decorator", ["DOCKER", "ALIAS", "MARK()"])
def test_module_level_decorator_alias_is_rejected(tmp_path: Path, decorator: str) -> None:
    source = (
        "import pytest\n"
        "MARK = pytest.mark.docker\n"
        "DOCKER = MARK()\n"
        "ALIAS = DOCKER\n"
        f"@{decorator}\n"
        "def test_aliased():\n"
        "    pass\n"
    )
    findings = _node_findings_for_source(tmp_path, source, "test_aliased")
    assert any("marked docker" in finding for finding in findings)


@pytest.mark.parametrize("unpack", ["EXTRA", "ALIAS", "{**ALIAS}"])
def test_pytest_param_named_options_with_mark_are_rejected(tmp_path: Path, unpack: str) -> None:
    source = (
        "import pytest\n"
        "DOCKER = pytest.mark.docker()\n"
        "EXTRA = {'marks': DOCKER}\n"
        "ALIAS = EXTRA\n"
        f"@pytest.mark.parametrize('value', [pytest.param(1, **{unpack})])\n"
        "def test_named_options(value):\n"
        "    assert value\n"
    )
    findings = _node_findings_for_source(tmp_path, source, "test_named_options")
    assert any("forbidden docker mark" in finding for finding in findings)


@pytest.mark.parametrize(
    ("initial_options", "mutation", "later_mutation", "marked"),
    [
        ("{'marks': pytest.mark.docker}", "EXTRA.pop('marks')", "", False),
        ("{'marks': pytest.mark.docker}", "removed = EXTRA.pop('marks')", "", False),
        ("{'marks': pytest.mark.docker}", "removed: object = EXTRA.pop('marks')", "", False),
        ("{'marks': pytest.mark.docker}", "del EXTRA['marks']", "", False),
        ("{'marks': pytest.mark.docker}", "EXTRA['marks'] = ()", "", False),
        ("{'marks': pytest.mark.docker}", "EXTRA.clear()", "", False),
        ("{'marks': pytest.mark.docker}", "EXTRA.update({'marks': ()})", "", False),
        ("{'marks': pytest.mark.docker}", "EXTRA.update({'id': 'value'})", "", True),
        ("{'marks': pytest.mark.docker}", "ALIAS = EXTRA\nALIAS.pop('marks')", "", False),
        ("{'marks': pytest.mark.docker}", "", "EXTRA.pop('marks')", True),
        ("{}", "EXTRA['marks'] = pytest.mark.docker", "", True),
        ("{}", "EXTRA.update({'marks': pytest.mark.docker})", "", True),
        ("{}", "EXTRA.update(marks=pytest.mark.docker)", "", True),
        ("{'marks': pytest.mark.docker}", "EXTRA.update(marks=())", "", False),
        ("{'marks': pytest.mark.docker}", "EXTRA.update(id='value')", "", True),
        (
            "{'marks': pytest.mark.docker}",
            "EXTRA.update({'marks': ()}, marks=pytest.mark.docker)",
            "",
            True,
        ),
        ("{}", "EXTRA.update({'marks': pytest.mark.docker}, marks=())", "", False),
        ("{}", "EXTRA.update({'marks': pytest.mark.docker})\nEXTRA.clear()", "", False),
        (
            "{'marks': pytest.mark.docker}",
            "EXTRA.clear()",
            "EXTRA.update({'marks': pytest.mark.docker})",
            False,
        ),
        (
            "{'marks': pytest.mark.docker}",
            "replacement = pytest.mark.docker\nreplacement = ()\nEXTRA['marks'] = replacement",
            "",
            False,
        ),
        (
            "{'marks': pytest.mark.docker}",
            "replacement = [pytest.mark.docker]\nreplacement = ()\n"
            "EXTRA.update({'marks': replacement})",
            "",
            False,
        ),
        (
            "{}",
            "replacement = [pytest.mark.docker]\nEXTRA['marks'] = replacement",
            "replacement = ()",
            True,
        ),
        (
            "{}",
            "replacement = ()\nif condition():\n    replacement = pytest.mark.docker\n"
            "EXTRA.update({'marks': replacement})",
            "",
            True,
        ),
    ],
)
def test_pytest_param_named_options_follow_dict_mutations(
    tmp_path: Path, initial_options: str, mutation: str, later_mutation: str, marked: bool
) -> None:
    source = (
        "import pytest\n"
        f"EXTRA = {initial_options}\n"
        f"{mutation}\n"
        "@pytest.mark.parametrize('value', [pytest.param(1, **EXTRA)])\n"
        "def test_node(value):\n"
        "    assert value\n"
        f"{later_mutation}\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_node")

    if marked:
        assert any("forbidden docker mark" in finding for finding in findings), findings
    else:
        assert findings == []


def test_repeated_mark_lists_do_not_repeat_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_mark_kind = ratchet._mark_kind
    scans = 0

    def count_mark_scan(node: ast.AST, aliases: ratchet._AliasScope) -> str | None:
        nonlocal scans
        scans += 1
        return original_mark_kind(node, aliases)

    monkeypatch.setattr(ratchet, "_mark_kind", count_mark_scan)
    assignments = "marks = [marks, marks]\n" * 12
    source = (
        "import pytest\n"
        "marks = ()\n"
        f"{assignments}"
        "@pytest.mark.parametrize('value', [pytest.param(1, marks=marks)])\n"
        "def test_node(value):\n"
        "    assert value\n"
    )

    assert _node_findings_for_source(tmp_path, source, "test_node") == []
    assert scans < 120


@pytest.mark.parametrize(
    ("initial_marks", "marked"), [("()", False), ("[pytest.mark.docker]", True)]
)
def test_long_chain_of_self_assignments_preserves_marks(
    tmp_path: Path, initial_marks: str, marked: bool
) -> None:
    assignments = "marks = marks\n" * 1_100
    source = (
        "import pytest\n"
        f"marks = {initial_marks}\n"
        f"{assignments}"
        "@pytest.mark.parametrize('value', [pytest.param(1, marks=marks)])\n"
        "def test_node(value):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_node")

    if marked:
        assert any("forbidden docker mark" in finding for finding in findings), findings
    else:
        assert findings == []


def test_pytest_param_non_literal_unpacking_is_safe(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n"
        "def make_options():\n"
        "    return {'id': 'value'}\n"
        "EXTRA = make_options()\n\n\n"
        "@pytest.mark.parametrize('value', [pytest.param(1, **EXTRA)])\n"
        "def test_non_literal_unpacking(value):\n"
        "    assert value\n"
    )
    tests_dir = tmp_path / "packages" / "factory" / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_bad.py").write_text(source, encoding="utf-8")
    node = "packages/factory/tests/test_bad.py::test_non_literal_unpacking"
    data = copy.deepcopy(_ledger_data())
    data["lessons"][0]["regression"] = [node]
    _write_ledger(tmp_path / "ratchet" / "lessons.yaml", data)

    report = check_ratchet(tmp_path)

    node_findings = [finding for finding in report.findings if node in finding]
    assert node_findings == []


def test_module_level_parametrize_cases_docker_is_rejected(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n"
        "CASES = [\n"
        "    pytest.param(1, marks=pytest.mark.docker),\n"
        "    pytest.param(2),\n"
        "]\n\n\n"
        "@pytest.mark.parametrize('value', CASES)\n"
        "def test_module_cases_docker(value):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_module_cases_docker")

    assert any("docker" in finding and "mark" in finding for finding in findings), findings


def test_aliased_module_level_parametrize_cases_docker_is_rejected(tmp_path: Path) -> None:
    source = (
        "import pytest as pt\n"
        "from pytest import mark as m\n"
        "from pytest import param as p\n\n"
        "CASES = [p(1, marks=m.docker), p(2)]\n"
        "CASES_ALIAS = CASES\n\n\n"
        "@pt.mark.parametrize('value', CASES_ALIAS)\n"
        "def test_aliased_module_cases_docker(value):\n"
        "    assert value\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_aliased_module_cases_docker")

    assert any("docker" in finding and "mark" in finding for finding in findings), findings


def test_decorator_ignores_later_cases_reassignment(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n"
        "CASES = [1]\n\n\n"
        "@pytest.mark.parametrize('value', CASES)\n"
        "def test_clean_cases(value):\n"
        "    assert value\n\n\n"
        "CASES = [pytest.param(1, marks=pytest.mark.docker)]\n"
    )
    tests_dir = tmp_path / "packages" / "factory" / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_bad.py").write_text(source, encoding="utf-8")
    node = "packages/factory/tests/test_bad.py::test_clean_cases"
    data = copy.deepcopy(_ledger_data())
    data["lessons"][0]["regression"] = [node]
    _write_ledger(tmp_path / "ratchet" / "lessons.yaml", data)

    report = check_ratchet(tmp_path)

    node_findings = [finding for finding in report.findings if node in finding]
    assert node_findings == []


def test_decorator_detects_earlier_cases_assignment_with_later_clean_reassignment(
    tmp_path: Path,
) -> None:
    source = (
        "import pytest\n\n"
        "CASES = [pytest.param(1, marks=pytest.mark.docker)]\n\n\n"
        "@pytest.mark.parametrize('value', CASES)\n"
        "def test_early_docker_cases(value):\n"
        "    assert value\n\n\n"
        "CASES = [1]\n"
    )

    findings = _node_findings_for_source(tmp_path, source, "test_early_docker_cases")

    assert any("docker" in finding and "mark" in finding for finding in findings), findings


def test_pytest_param_mark_object_as_data_is_not_a_docker_mark(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n\n"
        "@pytest.mark.parametrize(\n"
        "    'value',\n"
        "    [pytest.param(pytest.mark.docker)],\n"
        ")\n"
        "def test_param_mark_object_as_data(value):\n"
        "    assert value is not None\n"
    )
    tests_dir = tmp_path / "packages" / "factory" / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_bad.py").write_text(source, encoding="utf-8")
    node = "packages/factory/tests/test_bad.py::test_param_mark_object_as_data"
    data = copy.deepcopy(_ledger_data())
    data["lessons"][0]["regression"] = [node]
    _write_ledger(tmp_path / "ratchet" / "lessons.yaml", data)

    report = check_ratchet(tmp_path)

    node_findings = [finding for finding in report.findings if node in finding]
    assert node_findings == []


def test_function_scope_pytest_alias_cannot_hide_module_docker_decorator(tmp_path: Path) -> None:
    source = (
        "import pytest\n\n\n"
        "def helper():\n"
        "    from pytest import mark as pytest\n"
        "    return pytest\n\n\n"
        "@pytest.mark.docker\n"
        "def test_module_docker_decorator():\n"
        "    assert True\n"
    )

    findings = _node_findings_for_source(
        tmp_path,
        source,
        "test_module_docker_decorator",
    )

    assert any("marked docker" in finding for finding in findings), findings


def test_nul_byte_in_regression_path_is_a_finding(tmp_path: Path) -> None:
    data = copy.deepcopy(_ledger_data())
    data["lessons"][0]["regression"] = ["packages/factory/tests/test_bad\x00.py::test_any"]
    _write_ledger(tmp_path / "ratchet" / "lessons.yaml", data)

    report = check_ratchet(tmp_path)

    assert not report.ok
    assert any("NUL byte" in finding for finding in report.findings), report.findings


def test_symlinked_test_paths_escaping_approved_roots_are_rejected(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    outside = tmp_path / "outside"
    outside.mkdir(parents=True)
    (outside / "test_outside.py").write_text(
        "def test_outside():\n    assert True\n",
        encoding="utf-8",
    )
    tests_dir = repo_root / "packages" / "factory" / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_file_link.py").symlink_to(outside / "test_outside.py")
    (tests_dir / "linked_dir").symlink_to(outside, target_is_directory=True)
    data = copy.deepcopy(_ledger_data())
    data["lessons"][0]["regression"] = [
        "packages/factory/tests/test_file_link.py::test_outside",
        "packages/factory/tests/linked_dir/test_outside.py::test_outside",
    ]
    _write_ledger(repo_root / "ratchet" / "lessons.yaml", data)

    report = check_ratchet(repo_root)

    assert not report.ok
    escape_findings = [
        finding for finding in report.findings if "escapes approved test roots" in finding
    ]
    assert any("test_file_link.py" in finding for finding in escape_findings)
    assert any("linked_dir/test_outside.py" in finding for finding in escape_findings)


def test_compare_metric_samples_within_noise() -> None:
    result = compare_metric_samples([10, 11, 12], [10.5, 11.5, 12.5])

    assert result.verdict == "within_noise"
    assert result.baseline_mean == pytest.approx(11.0)
    assert result.candidate_mean == pytest.approx(11.5)
    assert result.delta == pytest.approx(0.5)
    assert result.pooled_sigma == pytest.approx(1.0)
    assert result.noise_floor == pytest.approx(2.0)


def test_compare_metric_samples_above_and_below_noise() -> None:
    above = compare_metric_samples([10, 11, 12], [20, 21, 22])
    below = compare_metric_samples([20, 21, 22], [10, 11, 12])

    assert above.verdict == "above_noise"
    assert above.delta == pytest.approx(10.0)
    assert above.noise_floor == pytest.approx(2.0)
    assert below.verdict == "below_noise"
    assert below.delta == pytest.approx(-10.0)
    assert below.noise_floor == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("baseline", "candidate", "expected_baseline_mean", "expected_candidate_mean"),
    [
        ([10], [20], 10.0, 20.0),
        ([10, 11], [20], 10.5, 20.0),
        ([10], [20, 21], 10.0, 20.5),
    ],
)
def test_compare_metric_samples_insufficient_samples(
    baseline: list[float],
    candidate: list[float],
    expected_baseline_mean: float,
    expected_candidate_mean: float,
) -> None:
    result = compare_metric_samples(baseline, candidate)

    assert result.verdict == "insufficient_samples"
    assert result.baseline_mean == pytest.approx(expected_baseline_mean)
    assert result.candidate_mean == pytest.approx(expected_candidate_mean)
    assert result.delta == pytest.approx(expected_candidate_mean - expected_baseline_mean)
    assert result.pooled_sigma == 0.0
    assert result.noise_floor == 0.0


def test_compare_metric_samples_zero_variance() -> None:
    equal = compare_metric_samples([5, 5], [5, 5])
    changed = compare_metric_samples([5, 5], [6, 6])

    assert equal.verdict == "within_noise"
    assert equal.delta == 0.0
    assert equal.noise_floor == 0.0
    assert changed.verdict == "above_noise"
    assert changed.delta == 1.0
    assert changed.noise_floor == 0.0


def test_compare_metric_samples_large_magnitudes_do_not_overflow() -> None:
    huge = compare_metric_samples([1e308, 1e308], [1e308, 1e308])
    spread = compare_metric_samples([-1e200, 1e200], [-1e200, 1e200])

    assert huge.verdict == "within_noise"
    assert huge.baseline_mean == pytest.approx(1e308)
    assert huge.candidate_mean == pytest.approx(1e308)
    assert huge.delta == 0.0
    assert huge.pooled_sigma == 0.0
    assert spread.verdict == "within_noise"
    assert spread.baseline_mean == 0.0
    assert spread.candidate_mean == 0.0
    assert spread.delta == 0.0
    assert spread.pooled_sigma == pytest.approx(math.sqrt(2.0) * 1e200)
    assert spread.noise_floor == pytest.approx(2.0 * math.sqrt(2.0) * 1e200)


def test_compare_metric_samples_exact_noise_boundary_is_within_noise() -> None:
    result = compare_metric_samples([5, 13], [17, 17])

    assert result.delta == 8.0
    assert result.noise_floor == 8.0
    assert result.verdict == "within_noise"


def test_compare_metric_samples_tiny_variance_does_not_underflow() -> None:
    result = compare_metric_samples([0.0, 2e-200], [2e-200, 2e-200])

    assert result.verdict == "within_noise"
    assert result.pooled_sigma == pytest.approx(1e-200, rel=1e-12, abs=0)
    assert result.noise_floor == pytest.approx(2e-200, rel=1e-12, abs=0)


def test_compare_metric_samples_scales_subnormal_sigma_before_rounding() -> None:
    smallest = math.ulp(0.0)
    result = compare_metric_samples([0.0, 0.0, smallest], [smallest] * 3)

    assert result.verdict == "within_noise"
    assert result.delta == smallest
    assert result.noise_floor == smallest


def test_compare_metric_samples_rounds_around_a_subnormal_midpoint() -> None:
    smallest = math.ulp(0.0)
    tie = compare_metric_samples([0.0, 1.0], [0.0, 0.0], sigma=smallest)
    above_tie = compare_metric_samples([0.0, 1.0], [0.0, smallest], sigma=smallest)

    assert tie.pooled_sigma == above_tie.pooled_sigma == 0.5
    assert tie.noise_floor == 0.0
    assert above_tie.noise_floor == smallest


def test_compare_metric_samples_compares_delta_before_rounding_means() -> None:
    next_float = math.nextafter(1.0, math.inf)
    result = compare_metric_samples([1.0, 1.0], [1.0, 1.0, next_float], sigma=0.5)

    assert result.baseline_mean == result.candidate_mean == 1.0
    assert result.delta > result.noise_floor > 0.0
    assert result.verdict == "above_noise"


def test_compare_metric_samples_scales_overflowing_pooled_sigma_before_rounding() -> None:
    largest = sys.float_info.max
    result = compare_metric_samples([-largest, largest], [-largest, largest], sigma=0.5)

    assert result.pooled_sigma == math.inf
    assert result.noise_floor == pytest.approx(largest / math.sqrt(2.0))
    assert result.verdict == "within_noise"


def test_compare_metric_samples_uses_its_own_decimal_context() -> None:
    with localcontext() as outer:
        outer.Emax = 0
        outer.Emin = 0
        outer.prec = 2
        outer.traps[Inexact] = True
        result = compare_metric_samples([0, 100], [100, 100])
        inexact = compare_metric_samples([0, 100, 100], [100, 100, 100])

    assert result.verdict == "within_noise"
    assert result.pooled_sigma == 50.0
    assert result.noise_floor == 100.0
    assert inexact.verdict == "within_noise"
    assert inexact.noise_floor == pytest.approx(81.64965809277261)


@pytest.mark.parametrize(
    ("baseline", "candidate", "sigma"),
    [
        ([], [1.0, 2.0], 2.0),
        ([1.0, 2.0], [], 2.0),
        ([1.0, float("nan")], [1.0, 2.0], 2.0),
        ([1.0, 2.0], [1.0, float("inf")], 2.0),
        ([1.0, float("-inf")], [1.0, 2.0], 2.0),
        ([1.0, 2.0], [1.0, 2.0], 0.0),
        ([1.0, 2.0], [1.0, 2.0], -1.0),
        ([1.0, 2.0], [1.0, 2.0], float("nan")),
        ([1.0, 2.0], [1.0, 2.0], float("inf")),
    ],
)
def test_compare_metric_samples_rejects_invalid_inputs(
    baseline: list[float],
    candidate: list[float],
    sigma: float,
) -> None:
    with pytest.raises(ValueError):
        compare_metric_samples(baseline, candidate, sigma=sigma)


def test_cli_success_prints_summary(capsys: pytest.CaptureFixture[str]) -> None:
    script = _check_script()

    code = script.main(["--repo-root", str(REPO_ROOT)])

    captured = capsys.readouterr()
    assert code == 0
    assert "ratchet: ok" in captured.out
    assert captured.err == ""


def test_cli_invalid_repo_returns_nonzero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "ratchet").mkdir()
    (tmp_path / "ratchet" / "lessons.yaml").write_text(
        "schema_version: '2'\nheld_out: []\nlessons: []\n",
        encoding="utf-8",
    )
    script = _check_script()

    code = script.main(["--repo-root", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 1
    assert "ratchet: failed" in captured.out
    assert captured.err.strip()


def _extract_junit_path(command: list[str]) -> Path:
    for item in command:
        if item.startswith("--junitxml="):
            return Path(item.split("=", 1)[1])
    raise AssertionError(f"no --junitxml argument in {command!r}")


def _write_junit(
    path: Path,
    nodes: list[str],
    *,
    skipped: set[str] | None = None,
    failed: set[str] | None = None,
    omitted: set[str] | None = None,
) -> None:
    skipped = skipped or set()
    failed = failed or set()
    omitted = omitted or set()
    root = ET.Element("testsuites")
    suite = ET.SubElement(
        root,
        "testsuite",
        name="pytest",
        tests=str(len(nodes)),
        failures=str(len(failed)),
        errors="0",
        skipped=str(len(skipped)),
    )
    for node in nodes:
        if node in omitted:
            continue
        path_part, name = node.split("::")
        classname = path_part.removesuffix(".py").replace("/", ".")
        case = ET.SubElement(
            suite,
            "testcase",
            classname=classname,
            name=name,
            time="0.001",
        )
        if node in skipped:
            ET.SubElement(case, "skipped", message="skipped")
        if node in failed:
            ET.SubElement(case, "failure", message="failed")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


@pytest.mark.parametrize(
    ("mark", "expression"),
    [
        ("docker", "docker"),
        ("skip", "skip(reason='not a regression')"),
        ("skipif", "skipif(False, reason='currently passes')"),
        ("xfail", "xfail(strict=False, reason='would XPASS')"),
    ],
)
def test_run_regressions_rejects_marks_added_by_collection_before_execution(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], mark: str, expression: str
) -> None:
    node_path = "packages/factory/tests/test_dynamic.py"
    test_file = tmp_path / node_path
    test_file.parent.mkdir(parents=True)
    test_file.write_text(
        "from pathlib import Path\ndef test_dynamic():\n    Path('executed').touch()\n",
        encoding="utf-8",
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = docker\n", encoding="utf-8")
    (tmp_path / "conftest.py").write_text(
        "import pytest\n"
        "@pytest.hookimpl(trylast=True)\n"
        "def pytest_collection_modifyitems(items):\n"
        f"    items[0].add_marker(pytest.mark.{expression})\n",
        encoding="utf-8",
    )
    node = f"{node_path}::test_dynamic"

    findings = _check_script()._verify_regressions(tmp_path, [node])

    assert findings
    assert not (tmp_path / "executed").exists()
    assert f"{node}: forbidden regression mark(s): {mark}" in capfd.readouterr().err


def test_cli_run_regressions_runs_unique_nodes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = _check_script()
    expected_nodes = list(check_ratchet(REPO_ROOT).regression_nodes)
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs))
        junit_path = _extract_junit_path(command)
        _write_junit(junit_path, command[-len(expected_nodes) :])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    code = script.main(["--repo-root", str(REPO_ROOT), "--run-regressions"])

    captured = capsys.readouterr()
    assert code == 0, captured
    assert "ratchet: ok" in captured.out
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command[:4] == [sys.executable, "-m", "pytest", "-q"]
    assert command[4].startswith("--junitxml=")
    assert command[5:7] == ["-p", "_service_factory_ratchet_guard"]
    assert command[7:] == expected_nodes
    assert kwargs.get("cwd") == REPO_ROOT
    assert kwargs.get("check") is False


@pytest.mark.parametrize(
    "failure_mode", ["skipped", "omitted", "failed", "nonzero", "bad_encoding"]
)
def test_cli_run_regressions_rejects_bad_junit_or_exit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure_mode: str,
) -> None:
    script = _check_script()
    nodes = list(check_ratchet(REPO_ROOT).regression_nodes)
    target = nodes[0]

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        junit_path = _extract_junit_path(command)
        returncode = 1 if failure_mode == "nonzero" else 0
        if failure_mode == "skipped":
            _write_junit(junit_path, nodes, skipped={target})
        elif failure_mode == "omitted":
            _write_junit(junit_path, nodes, omitted={target})
        elif failure_mode == "failed":
            _write_junit(junit_path, nodes, failed={target})
        elif failure_mode == "bad_encoding":
            junit_path.write_text(
                '<?xml version="1.0" encoding="x-unknown-encoding"?>\n<testsuites></testsuites>\n',
                encoding="utf-8",
            )
        else:
            _write_junit(junit_path, nodes)
        return subprocess.CompletedProcess(command, returncode, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    code = script.main(["--repo-root", str(REPO_ROOT), "--run-regressions"])

    captured = capsys.readouterr()
    assert code == 1
    assert target in captured.err
    if failure_mode == "skipped":
        assert "skip" in captured.err
    if failure_mode == "failed":
        assert "fail" in captured.err
    if failure_mode == "bad_encoding":
        assert "invalid JUnit XML" in captured.err
