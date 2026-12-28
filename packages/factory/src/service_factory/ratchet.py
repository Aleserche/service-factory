"""Read-only ratchet ledger validation and noise-aware metric comparison."""

from __future__ import annotations

import ast
import importlib
import math
import re
import sys
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from yaml.constructor import ConstructorError
from yaml.error import Mark
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, Node, ScalarNode

LAYERS: tuple[str, ...] = ("harness", "harness_memory", "loop", "graph")
BOUNDARIES: tuple[str, ...] = ("verifier", "evidence", "approval")

REQUIRED_LESSONS: dict[str, tuple[str, str]] = {
    "protected-files-read-only": ("protected-file-write", "harness"),
    "gate-environment-allowlist": ("gate-secret-leak", "harness"),
    "gate-room-descriptor-containment": ("gate-room-cleanup-escape", "harness"),
    "unsupported-fs-serial-fallback": ("unsupported-fs-api-import-crash", "harness"),
    "gate-room-unreadable-cleanup": ("gate-room-cleanup-leftover", "harness"),
    "resume-skips-completed-builder": ("resume-repeats-completed-builder", "harness_memory"),
    "pending-tool-reconciliation": ("duplicate-tool-side-effect", "harness_memory"),
    "gate-reuse-input-identity": ("stale-gate-pass-reused", "harness_memory"),
    "evidence-atomic-before-row": ("gate-row-without-durable-evidence", "harness_memory"),
    "factory-contract-test-required": (
        "integration-gate-passes-without-contract-check",
        "loop",
    ),
    "repeat-verifier-failure-stops": ("repair-loop-repeats-identical-failure", "loop"),
    "malformed-junit-fails-closed": ("malformed-junit-treated-as-pass", "loop"),
    "room-paths-normalized-before-redaction": ("room-path-redaction-skew", "loop"),
    "manual-edit-attribution-truthful": ("manual-edit-misreport", "loop"),
    "symlinked-workspace-root-manual-edits": ("symlinked-root-false-manual-edits", "loop"),
    "contract-correlation-requires-marker-or-capture": (
        "captureless-literal-key-false-pass",
        "loop",
    ),
    "contract-dod-key-groups": ("distinct-dod-keys-rejected-or-duplicate-dispatch", "loop"),
    "kafka-per-record-delivery": ("producer-wide-delivery-ack", "loop"),
    "bounded-http-metric-labels": ("unbounded-http-metric-cardinality", "loop"),
    "topic-aware-readiness": ("readiness-ignores-output-topic", "loop"),
    "served-openapi-contract": ("served-openapi-drifts-from-spec", "loop"),
    "conditional-consumer-scaffolding": ("unused-consumer-scaffolding", "loop"),
    "generated-env-example-valid": ("example-env-breaks-startup", "loop"),
    "dotenv-excluded-from-build-context": ("docker-build-context-leaks-dotenv", "harness"),
    "generated-problem-response-preserves-headers": (
        "problem-response-drops-headers",
        "loop",
    ),
    "dod-timeout-honored": ("dod-timeout-ignored", "loop"),
    "dod-fixture-single-source": ("embedded-dod-definition-drift", "loop"),
    "generated-operability-docs": ("kubernetes-prerequisites-undocumented", "loop"),
    "unhandled-http-500-recorded": ("unhandled-500-bypasses-metrics", "loop"),
    "bounded-publish-and-async-probes": (
        "worker-pool-probe-starvation",
        "loop",
    ),
    "supervised-kafka-poller": ("poller-failure-unsupervised", "loop"),
    "pre-parse-request-byte-limit": ("unbounded-request-body-before-parse", "loop"),
    "bounded-readiness-without-topic-creation": (
        "readiness-timeout-budget-and-side-effect",
        "loop",
    ),
    "callback-ack-metrics-and-correlated-failures": (
        "late-ack-metric-and-undifferentiated-503-logging",
        "loop",
    ),
    "compose-kafka-internal-healthcheck": (
        "compose-kafka-healthcheck-host-listener",
        "loop",
    ),
    "kafka-client-log-endpoint-redaction": (
        "native-kafka-client-endpoint-logging",
        "loop",
    ),
    "contract-exactly-one-observation-window": (
        "delivery-and-contract-tests-too-weak",
        "loop",
    ),
    "parallel-gate-isolation-and-fallback": ("gate-mutates-shared-workspace", "graph"),
    "parallel-evidence-order-durable": ("verifier-evidence-reordered-or-lost", "graph"),
    "approval-digest-and-scope-bound": ("stale-or-unscoped-approval-released", "graph"),
    "approval-metadata-redaction": ("approval-metadata-leaks-scope-values", "graph"),
}

REQUIRED_BOUNDARY_CANARIES: dict[str, tuple[str, ...]] = {
    "verifier": (
        "packages/factory/tests/test_contract_gate.py::"
        "test_g5_requires_exact_factory_contract_test_node",
        "packages/factory/tests/test_contract_gate.py::"
        "test_g5_fails_when_exact_factory_contract_node_fails",
        "packages/factory/tests/test_contract_gate.py::"
        "test_g5_does_not_count_skipped_exact_node_with_passing_bystander",
        "packages/factory/tests/test_parallel_gates.py::"
        "test_parallel_gate_failure_evidence_matches_serial",
        "packages/factory/tests/test_parallel_gates.py::"
        "test_parallel_gates_fall_back_to_serial_for_symlinked_workspace",
        "packages/factory/tests/test_parallel_gates.py::"
        "test_parallel_gates_cleanup_preserves_replacement_tree",
    ),
    "evidence": (
        "packages/factory/tests/test_gate_reuse.py::"
        "test_run_verifier_gates_reuses_only_latest_valid_pass_for_same_inputs",
        "packages/factory/tests/test_gate_reuse.py::"
        "test_run_verifier_gates_disables_reuse_when_non_volatile_symlink_present",
        "packages/factory/tests/test_gate_reuse.py::"
        "test_run_verifier_gates_reruns_only_gate_with_unreadable_artifact",
        "packages/factory/tests/test_gate_reuse.py::test_incomplete_symlink_scan_disables_reuse",
        "packages/factory/tests/test_gate_reuse.py::"
        "test_gate_json_write_failure_cannot_leave_a_reusable_row",
        "packages/factory/tests/test_parallel_gates.py::"
        "test_parallel_gates_persist_earlier_gates_while_later_gate_runs",
        "packages/factory/tests/test_parallel_gates.py::"
        "test_pytest_gate_preserves_malformed_junit_parse_failure",
        "packages/factory/tests/test_parallel_gates.py::"
        "test_static_gate_normalizes_room_path_before_redaction",
        "packages/factory/tests/test_parallel_gates.py::"
        "test_parallel_gate_failure_evidence_matches_serial",
        "packages/factory/tests/test_release_report.py::"
        "test_manual_edits_measure_attributed_unexplained_unaccounted_missing_and_volatile",
        "packages/factory/tests/test_release_report.py::"
        "test_manual_edits_do_not_report_missing_files_for_symlinked_workspace_root",
    ),
    "approval": (
        "packages/factory/tests/test_build_pipeline.py::"
        "test_resume_verifies_approval_before_builder_and_writes_nothing_on_mismatch",
        "packages/factory/tests/test_approval_scope.py::"
        "test_verify_approval_rejects_scope_change_and_accepts_match",
        "packages/factory/tests/test_approval_scope.py::"
        "test_resume_rejects_release_target_change_before_mutation",
        "packages/factory/tests/test_approval_scope.py::"
        "test_resume_rejects_changed_kafka_broker_before_mutation",
        "packages/factory/tests/test_approvals.py::"
        "test_verify_recorded_approval_rejects_tampered_artifact",
        "packages/factory/tests/test_approval_scope.py::"
        "test_approval_metadata_redacts_configured_scope_values_for_human_and_replay",
    ),
}

REQUIRED_BOUNDARY_ENFORCEMENT: dict[str, tuple[str, ...]] = {
    "verifier": (
        "service_factory.gates.reporter:gate_evidence_is_valid",
        "service_factory.gates.runner:run_verifier_gates",
        "service_factory.gates.runner:_gate_pytest",
        "service_factory.gates.isolation:gate_room_lifecycle",
    ),
    "evidence": (
        "service_factory.gates.reuse:find_reusable_gate",
        "service_factory.gates.identity:gate_input_digest",
        "service_factory.gates.evidence:write_gate_evidence_file",
        "service_factory.gates.runner:_parse_junit",
        "service_factory.gates.runner:_normalize_workspace_text",
        "service_factory.gates.reporter:compute_manual_edits",
        "service_factory.gates.runner:run_verifier_gates",
        "service_factory.gates.reporter:gate_evidence_is_valid",
    ),
    "approval": (
        "service_factory.approvals:verify_recorded_approval",
        "service_factory.approvals:load_committed_approval_payload",
        "service_factory.approvals:compute_run_digests",
        "service_factory.release.scope:target_scope_digest",
        "service_factory.pipeline.resume:validate_resume_inputs",
        "service_factory.approvals:_decide_run",
    ),
}

_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_PRODUCTION_MODULE_PREFIXES = ("factory_harness.", "service_factory.")
_TEST_PATH_PREFIXES = ("packages/factory/tests/", "packages/harness/tests/")


def _held_out_errors(value: object) -> list[str]:
    if not isinstance(value, list) or not value:
        return ["held_out must be a non-empty list of fixture slugs"]
    errors: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not _SLUG_PATTERN.fullmatch(item):
            errors.append(f"held_out entry is not a valid slug: {item!r}")
            continue
        if item in seen:
            errors.append(f"duplicate held_out fixture: {item}")
            continue
        seen.add(item)
    return errors


def _lessons_shape_error(value: object) -> str | None:
    if not isinstance(value, list) or not value:
        return "lessons must be a non-empty list"
    return None


def _check_single_line(value: str, field: str, max_length: int) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError(f"{field} must be single-line")
    if not value.strip():
        raise ValueError(f"{field} must not be blank")
    if len(value) > max_length:
        raise ValueError(f"{field} must be at most {max_length} characters")
    return value


class RatchetLesson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    failure_class: str
    symptom: str
    layer: str
    rule: str
    enforced_by: list[str]
    regression: list[str]
    fixtures: list[str]
    boundary: str | None
    origin: str

    @field_validator("id", "failure_class")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        if not _SLUG_PATTERN.fullmatch(value):
            raise ValueError("slug must match ^[a-z0-9][a-z0-9-]*$")
        return value

    @field_validator("symptom")
    @classmethod
    def _validate_symptom(cls, value: str) -> str:
        return _check_single_line(value, "symptom", 240)

    @field_validator("rule")
    @classmethod
    def _validate_rule(cls, value: str) -> str:
        return _check_single_line(value, "rule", 240)

    @field_validator("origin")
    @classmethod
    def _validate_origin(cls, value: str) -> str:
        return _check_single_line(value, "origin", 120)

    @field_validator("layer")
    @classmethod
    def _validate_layer(cls, value: str) -> str:
        if value not in LAYERS:
            raise ValueError(f"unknown layer '{value}'")
        return value

    @field_validator("boundary")
    @classmethod
    def _validate_boundary(cls, value: str | None) -> str | None:
        if value is not None and value not in BOUNDARIES:
            raise ValueError(f"unknown boundary '{value}'")
        return value

    @field_validator("enforced_by")
    @classmethod
    def _validate_enforced_by(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("enforced_by must be a non-empty list")
        return value

    @field_validator("regression")
    @classmethod
    def _validate_regression(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("regression must be a non-empty list")
        return value

    @field_validator("fixtures")
    @classmethod
    def _validate_fixtures(cls, value: list[str]) -> list[str]:
        for item in value:
            if not _SLUG_PATTERN.fullmatch(item):
                raise ValueError(f"fixture slug is invalid: {item!r}")
        return value


class RatchetLedger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"]
    held_out: list[str]
    lessons: list[RatchetLesson]

    @field_validator("held_out")
    @classmethod
    def _validate_held_out(cls, value: list[str]) -> list[str]:
        errors = _held_out_errors(value)
        if errors:
            raise ValueError(errors[0])
        return value

    @field_validator("lessons")
    @classmethod
    def _validate_lessons(cls, value: list[RatchetLesson]) -> list[RatchetLesson]:
        error = _lessons_shape_error(value)
        if error is not None:
            raise ValueError(error)
        return value


@dataclass(frozen=True)
class RatchetReport:
    ok: bool
    findings: tuple[str, ...]
    lesson_count: int
    layer_counts: dict[str, int]
    boundary_counts: dict[str, int]
    regression_nodes: tuple[str, ...]
    fixtures: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "findings": list(self.findings),
            "lesson_count": self.lesson_count,
            "layer_counts": dict(self.layer_counts),
            "boundary_counts": dict(self.boundary_counts),
            "regression_nodes": list(self.regression_nodes),
            "fixtures": list(self.fixtures),
        }


@dataclass(frozen=True)
class NoiseComparison:
    verdict: str
    baseline_mean: float
    candidate_mean: float
    delta: float
    pooled_sigma: float
    noise_floor: float


def _finite_samples(values: Sequence[float], label: str) -> list[float]:
    try:
        samples = [float(value) for value in values]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} samples must be finite numbers") from exc
    if not samples:
        raise ValueError("baseline and candidate samples must be non-empty")
    for sample in samples:
        if not math.isfinite(sample):
            raise ValueError(f"{label} samples must be finite")
    return samples


def compare_metric_samples(
    baseline: Sequence[float],
    candidate: Sequence[float],
    *,
    sigma: float = 2.0,
) -> NoiseComparison:
    baseline_values = _finite_samples(baseline, "baseline")
    candidate_values = _finite_samples(candidate, "candidate")
    try:
        sigma_value = float(sigma)
    except (TypeError, ValueError) as exc:
        raise ValueError("sigma must be finite and positive") from exc
    if not math.isfinite(sigma_value) or sigma_value <= 0:
        raise ValueError("sigma must be finite and positive")

    baseline_exact_mean = _exact_mean(baseline_values)
    candidate_exact_mean = _exact_mean(candidate_values)
    baseline_mean = float(baseline_exact_mean)
    candidate_mean = float(candidate_exact_mean)
    exact_delta = candidate_exact_mean - baseline_exact_mean
    delta = _report_float(exact_delta)
    if len(baseline_values) < 2 or len(candidate_values) < 2:
        return NoiseComparison(
            verdict="insufficient_samples",
            baseline_mean=baseline_mean,
            candidate_mean=candidate_mean,
            delta=delta,
            pooled_sigma=0.0,
            noise_floor=0.0,
        )

    baseline_variance = _exact_variance(baseline_values, baseline_exact_mean)
    candidate_variance = _exact_variance(candidate_values, candidate_exact_mean)
    pooled_variance = (baseline_variance + candidate_variance) / 2
    squared_noise_floor = Fraction(sigma_value) ** 2 * pooled_variance
    if exact_delta**2 <= squared_noise_floor:
        verdict = "within_noise"
    elif exact_delta > 0:
        verdict = "above_noise"
    else:
        verdict = "below_noise"
    return NoiseComparison(
        verdict=verdict,
        baseline_mean=baseline_mean,
        candidate_mean=candidate_mean,
        delta=delta,
        pooled_sigma=_sqrt_fraction(pooled_variance),
        noise_floor=_sqrt_fraction(squared_noise_floor),
    )


def _exact_mean(samples: Sequence[float]) -> Fraction:
    return sum((Fraction(value) for value in samples), Fraction(0)) / len(samples)


def _exact_variance(samples: Sequence[float], mean: Fraction) -> Fraction:
    return sum(((Fraction(value) - mean) ** 2 for value in samples), Fraction(0)) / (
        len(samples) - 1
    )


def _report_float(value: Fraction) -> float:
    try:
        return float(value)
    except OverflowError:
        return math.inf if value > 0 else -math.inf


def _sqrt_fraction(value: Fraction) -> float:
    if not value:
        return 0.0
    with localcontext(
        Context(prec=60, rounding=ROUND_HALF_EVEN, Emax=9999, Emin=-9999, clamp=0, traps=[])
    ):
        decimal_value = Decimal(value.numerator) / Decimal(value.denominator)
        estimate = min(float(decimal_value.sqrt()), sys.float_info.max)

    # The Decimal estimate is at most one float away. Compare against the exact
    # midpoint to avoid double rounding, including at subnormal and overflow edges.
    exact_estimate = Fraction(estimate)
    root_is_higher = value > exact_estimate**2
    direction = math.inf if root_is_higher else -math.inf
    neighbor = math.nextafter(estimate, direction)
    exact_neighbor = Fraction(neighbor) if math.isfinite(neighbor) else Fraction(2**1024)
    midpoint = (exact_estimate + exact_neighbor) / 2
    squared_midpoint = midpoint**2
    if value == squared_midpoint:
        return _report_float(midpoint)
    if (value > squared_midpoint) == root_is_higher:
        return neighbor
    return estimate


FORBIDDEN_REGRESSION_MARKS = frozenset({"docker", "skip", "skipif", "xfail"})
_PYTEST_SKIP_CALLS = frozenset({"pytest.skip", "pytest.xfail"})


def _node_end(node: ast.stmt | ast.expr) -> tuple[int, int]:
    return (node.end_lineno or node.lineno, node.end_col_offset or node.col_offset)


def _literal_if_branch(node: ast.AST) -> list[ast.stmt] | None:
    if isinstance(node, ast.If) and isinstance(node.test, ast.Constant):
        return node.body if node.test.value else node.orelse
    return None


def _import_aliases(node: ast.Import | ast.ImportFrom) -> dict[str, str | None]:
    aliases: dict[str, str | None] = {}
    if isinstance(node, ast.Import):
        for alias in node.names:
            local = alias.asname or alias.name.split(".")[0]
            aliases[local] = "pytest" if alias.name == "pytest" else None
        return aliases
    from_pytest = node.level == 0 and node.module in {"pytest", "_pytest.outcomes", "_pytest.mark"}
    for alias in node.names:
        if alias.name != "*":
            aliases[alias.asname or alias.name] = f"pytest.{alias.name}" if from_pytest else None
    return aliases


class _AliasScope:
    def __init__(
        self, parent: _AliasScope | None = None, *, parameters: Sequence[ast.arg] | None = None
    ) -> None:
        self.parent = parent
        self.parameters = None if parameters is None else {arg.arg for arg in parameters}
        self.module = self if parent is None else parent.module
        self.global_names: set[str] = set()
        self.bindings: dict[str, list[tuple[tuple[int, int], str | ast.Dict | None]]] = {}
        self.dict_mark_writes: dict[ast.Dict, list[tuple[tuple[int, int], ast.expr | None]]] = {}

    @property
    def is_function(self) -> bool:
        return self.parameters is not None

    def bind(
        self, node: ast.stmt, name: str, target: str | ast.Dict | None, *, reachable: bool
    ) -> None:
        # An assignment's own RHS and annotations are evaluated before it binds the name.
        bindings = self.bindings.setdefault(name, [])
        if reachable:
            bindings.append((_node_end(node), target))

    def resolve(
        self, name: str, position: tuple[int, int], *, final_module: bool = False
    ) -> str | ast.Dict | None:
        bindings = self.bindings.get(name, ())
        if self.parent is None and final_module and bindings:
            return bindings[-1][1]
        binding_index = bisect_right(bindings, position, key=lambda binding: binding[0])
        if binding_index:
            return bindings[binding_index - 1][1]
        if self.is_function and name in self.global_names:
            return self.module.resolve(name, position, final_module=True)
        if self.parameters is not None and (name in self.parameters or name in self.bindings):
            return None
        if self.parent is not None:
            # Function bodies run after module initialization; their own bindings
            # and any enclosing function bindings still use source order.
            return self.parent.resolve(
                name, position, final_module=final_module or self.is_function
            )
        return name


def _assignment_alias(node: ast.expr, aliases: _AliasScope) -> str | ast.Dict | None:
    if isinstance(node, ast.Dict):
        return node
    if isinstance(node, ast.Name):
        return aliases.resolve(node.id, (node.lineno, node.col_offset))
    if isinstance(node, ast.Call):
        kind = _mark_kind(node, aliases)
        if kind in FORBIDDEN_REGRESSION_MARKS:
            return f"pytest.mark.{kind}"
    return _resolve_dotted(node, aliases)


def _collect_scope_aliases(node: ast.AST, aliases: _AliasScope, *, reachable: bool = True) -> None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    if isinstance(node, ast.Global):
        aliases.global_names.update(node.names)
        return
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        for name, target in _import_aliases(node).items():
            aliases.bind(node, name, target, reachable=reachable)
        return
    if isinstance(node, ast.Assign):
        value = _assignment_alias(node.value, aliases) if reachable else None
        if reachable:
            _record_dict_method_write(node.value, aliases)
        for target in node.targets:
            if isinstance(target, ast.Name):
                aliases.bind(node, target.id, value, reachable=reachable)
            elif reachable:
                _record_subscript_mark_write(node, target, node.value, aliases)
        return
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        if reachable:
            _record_dict_method_write(node.value, aliases)
        if isinstance(node.target, ast.Name):
            value = _assignment_alias(node.value, aliases) if reachable else None
            aliases.bind(node, node.target.id, value, reachable=reachable)
        elif reachable:
            _record_subscript_mark_write(node, node.target, node.value, aliases)
        return
    if reachable and isinstance(node, ast.Delete):
        for target in node.targets:
            _record_subscript_mark_write(node, target, None, aliases)
        return
    if reachable and isinstance(node, ast.Expr):
        _record_dict_method_write(node.value, aliases)
        return
    branch = _literal_if_branch(node)
    if branch is not None and isinstance(node, ast.If):
        # A dead branch still declares locals but cannot replace a live binding.
        for statements in (node.body, node.orelse):
            branch_reachable = reachable and statements is branch
            if branch_reachable or aliases.is_function:
                for statement in statements:
                    _collect_scope_aliases(statement, aliases, reachable=branch_reachable)
        return
    if aliases.is_function:
        for child in ast.iter_child_nodes(node):
            _collect_scope_aliases(child, aliases, reachable=reachable)


def _scope_aliases(
    statements: Sequence[ast.stmt],
    parent_aliases: _AliasScope | None = None,
    *,
    parameters: Sequence[ast.arg] | None = None,
) -> _AliasScope:
    aliases = _AliasScope(parent_aliases, parameters=parameters)
    for statement in statements:
        _collect_scope_aliases(statement, aliases)
    return aliases


def _function_parameters(args: ast.arguments) -> list[ast.arg]:
    parameters = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    parameters.extend(arg for arg in (args.vararg, args.kwarg) if arg is not None)
    return parameters


def _function_header_expressions(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    parameters: Sequence[ast.arg],
) -> list[ast.AST]:
    expressions: list[ast.AST] = list(node.decorator_list)
    expressions.extend(node.args.defaults)
    expressions.extend(default for default in node.args.kw_defaults if default is not None)
    for arg in parameters:
        if arg.annotation is not None:
            expressions.append(arg.annotation)
    if node.returns is not None:
        expressions.append(node.returns)
    return expressions


@dataclass
class _TestFunction:
    node: ast.FunctionDef | ast.AsyncFunctionDef
    issues: list[str]


def _collect_node_call_issues(
    node: ast.AST,
    scope_aliases: _AliasScope,
    body_base_aliases: _AliasScope,
    issues: list[str],
    *,
    functions: dict[tuple[str, ...], list[_TestFunction]] | None = None,
    class_names: tuple[str, ...] = (),
) -> None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        parameters = _function_parameters(node.args)
        for expression in _function_header_expressions(node, parameters):
            _collect_node_call_issues(expression, scope_aliases, body_base_aliases, issues)
        local_aliases = _scope_aliases(node.body, body_base_aliases, parameters=parameters)
        if functions is not None:
            function = _TestFunction(node, [])
            functions.setdefault((*class_names, node.name), []).append(function)
            if node.name.startswith("test"):
                issues = function.issues
        # Nested definitions belong to this callable, not to another collected node.
        for statement in node.body:
            _collect_node_call_issues(statement, local_aliases, local_aliases, issues)
        return
    if isinstance(node, ast.ClassDef):
        for decorator in node.decorator_list:
            _collect_node_call_issues(decorator, scope_aliases, body_base_aliases, issues)
        for base in node.bases:
            _collect_node_call_issues(base, scope_aliases, body_base_aliases, issues)
        for keyword in node.keywords:
            _collect_node_call_issues(
                keyword.value,
                scope_aliases,
                body_base_aliases,
                issues,
            )
        # A class namespace is visible to its statement headers, not to nested bodies.
        class_aliases = _scope_aliases(node.body, body_base_aliases)
        for statement in node.body:
            _collect_node_call_issues(
                statement,
                class_aliases,
                body_base_aliases,
                issues,
                functions=functions,
                class_names=(*class_names, node.name),
            )
        return
    if isinstance(node, ast.Call):
        resolved = _resolve_dotted(node.func, scope_aliases)
        if resolved in _PYTEST_SKIP_CALLS:
            issues.append(f"calls {resolved} at line {node.lineno}")
    branch = _literal_if_branch(node)
    children = ast.iter_child_nodes(node) if branch is None else branch
    for child in children:
        _collect_node_call_issues(
            child,
            scope_aliases,
            body_base_aliases,
            issues,
            functions=functions,
            class_names=class_names,
        )


@dataclass(frozen=True)
class _ModuleAssignment:
    position: tuple[int, int]
    value: ast.AST
    conditional: bool


def _collect_module_assignments(
    node: ast.AST,
    assignments: dict[str, list[_ModuleAssignment]],
    *,
    conditional: bool = False,
) -> None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    if isinstance(node, ast.Assign):
        assignment = _ModuleAssignment(_node_end(node), node.value, conditional)
        for target in node.targets:
            if isinstance(target, ast.Name):
                assignments.setdefault(target.id, []).append(assignment)
        return
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        if node.value is not None:
            assignments.setdefault(node.target.id, []).append(
                _ModuleAssignment(_node_end(node), node.value, conditional)
            )
        return
    branch = _literal_if_branch(node)
    if branch is not None:
        for statement in branch:
            _collect_module_assignments(statement, assignments, conditional=conditional)
        return
    for child in ast.iter_child_nodes(node):
        _collect_module_assignments(child, assignments, conditional=True)


def _assignments_before(
    name: str,
    position: tuple[int, int],
    assignments: dict[str, list[_ModuleAssignment]],
) -> list[_ModuleAssignment]:
    return [
        assignment for assignment in assignments.get(name, ()) if assignment.position < position
    ]


def _mark_kinds_in_spec(
    node: ast.AST,
    aliases: _AliasScope,
    assignments: dict[str, list[_ModuleAssignment]],
) -> set[str]:
    kinds: set[str] = set()
    pending = [node]
    visited: set[ast.AST] = set()
    while pending:
        expression = pending.pop()
        if expression in visited:
            continue
        # AST identity includes the source position: repeated reads can share an
        # RHS without conflating different assignments to the same name.
        visited.add(expression)
        kind = _mark_kind(expression, aliases)
        if kind in FORBIDDEN_REGRESSION_MARKS:
            kinds.add(kind)
        if isinstance(expression, ast.Name):
            history = assignments.get(expression.id, ())
            position = (expression.lineno, expression.col_offset)
            end = bisect_left(history, position, key=lambda assignment: assignment.position)
            # A definite assignment replaces older values; a branch of unknown
            # truth may leave them intact.
            for index in range(end - 1, -1, -1):
                assignment = history[index]
                pending.append(assignment.value)
                if not assignment.conditional:
                    break
        elif not isinstance(expression, ast.Attribute):
            pending.extend(ast.iter_child_nodes(expression))
    return kinds


def _literal_dict_marks(node: ast.expr, aliases: _AliasScope) -> ast.expr | None:
    mapping = _assignment_alias(node, aliases)
    if not isinstance(mapping, ast.Dict):
        return None
    position = (node.lineno, node.col_offset)
    for written_at, marks in reversed(aliases.dict_mark_writes.get(mapping, ())):
        if written_at <= position:
            return marks
    marks = None
    for key, value in zip(mapping.keys, mapping.values, strict=True):
        if _is_marks_key(key):
            marks = value
        elif key is None:
            unpacked_marks = _literal_dict_marks(value, aliases)
            if unpacked_marks is not None:
                marks = unpacked_marks
    return marks


def _is_marks_key(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == "marks"


def _record_dict_mark_write(
    node: ast.stmt | ast.expr, receiver: ast.expr, marks: ast.expr | None, aliases: _AliasScope
) -> None:
    mapping = _assignment_alias(receiver, aliases)
    if isinstance(mapping, ast.Dict):
        # Aliases share the literal's identity. A write of None removes the key.
        aliases.dict_mark_writes.setdefault(mapping, []).append((_node_end(node), marks))


def _record_subscript_mark_write(
    node: ast.stmt, target: ast.expr, marks: ast.expr | None, aliases: _AliasScope
) -> None:
    if isinstance(target, ast.Subscript) and _is_marks_key(target.slice):
        _record_dict_mark_write(node, target.value, marks, aliases)


def _record_dict_method_write(call: ast.expr, aliases: _AliasScope) -> None:
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
        return
    method = call.func.attr
    if method == "clear" and not call.args and not call.keywords:
        _record_dict_mark_write(call, call.func.value, None, aliases)
    elif (
        method == "pop"
        and not call.keywords
        and len(call.args) in {1, 2}
        and _is_marks_key(call.args[0])
    ):
        _record_dict_mark_write(call, call.func.value, None, aliases)
    elif method == "update" and len(call.args) <= 1:
        marks: ast.expr | None = None
        writes_marks = False
        if call.args:
            if not isinstance(call.args[0], ast.Dict):
                return
            positional_marks = _literal_dict_marks(call.args[0], aliases)
            if positional_marks is not None:
                marks = positional_marks
                writes_marks = True
        for keyword in call.keywords:
            if keyword.arg is None:
                return
            if keyword.arg == "marks":
                marks = keyword.value
                writes_marks = True
        if writes_marks:
            _record_dict_mark_write(call, call.func.value, marks, aliases)


def _param_mark_kinds(
    node: ast.AST,
    aliases: _AliasScope,
    assignments: dict[str, list[_ModuleAssignment]],
    seen: set[str] | None = None,
) -> set[str]:
    if seen is None:
        seen = set()
    kinds: set[str] = set()
    if isinstance(node, ast.Name):
        if node.id not in seen:
            for assignment in _assignments_before(
                node.id,
                (node.lineno, node.col_offset),
                assignments,
            ):
                kinds |= _param_mark_kinds(
                    assignment.value,
                    aliases,
                    assignments,
                    seen | {node.id},
                )
        return kinds
    if isinstance(node, ast.Call):
        if _resolve_dotted(node.func, aliases) == "pytest.param":
            for keyword in node.keywords:
                marks = None
                if keyword.arg == "marks":
                    marks = keyword.value
                elif keyword.arg is None:
                    marks = _literal_dict_marks(keyword.value, aliases)
                if marks is not None:
                    kinds |= _mark_kinds_in_spec(marks, aliases, assignments)
            return kinds
        for child in ast.iter_child_nodes(node):
            kinds |= _param_mark_kinds(child, aliases, assignments, seen)
        return kinds
    for child in ast.iter_child_nodes(node):
        kinds |= _param_mark_kinds(child, aliases, assignments, seen)
    return kinds


def _resolve_dotted(node: ast.AST, aliases: _AliasScope) -> str | None:
    if isinstance(node, ast.Name):
        binding = aliases.resolve(node.id, (node.lineno, node.col_offset))
        return binding if isinstance(binding, str) else None
    if isinstance(node, ast.Attribute):
        base = _resolve_dotted(node.value, aliases)
        if base is not None:
            return f"{base}.{node.attr}"
    return None


def _mark_kind(node: ast.AST, aliases: _AliasScope) -> str | None:
    if isinstance(node, ast.Call):
        node = node.func
    dotted = _resolve_dotted(node, aliases)
    if dotted is None:
        return None
    parts = dotted.split(".")
    if len(parts) >= 3 and parts[-3] == "pytest" and parts[-2] == "mark":
        return parts[-1]
    return None


@dataclass
class _TestFileInspection:
    error: str | None
    functions: dict[tuple[str, ...], list[_TestFunction]]
    module_issues: tuple[str, ...]
    aliases: _AliasScope
    assignments: dict[str, list[_ModuleAssignment]]


class _Checker:
    def __init__(self, repo_root: Path, add: Callable[[str], None]) -> None:
        self.repo_root = repo_root
        self.add = add
        self._modules: dict[str, tuple[Any | None, str | None]] = {}
        self._test_files: dict[str, _TestFileInspection] = {}

    def validate_enforcement(self, item: str, context: str) -> None:
        if item.count(":") != 1:
            self.add(f"{context}: enforcement '{item}' must be module:symbol")
            return
        module_name, symbol = item.split(":", 1)
        parts = module_name.split(".")
        if (
            not module_name
            or not symbol
            or not symbol.isidentifier()
            or not all(part.isidentifier() for part in parts)
        ):
            self.add(f"{context}: enforcement '{item}' must be module:symbol")
            return
        if not module_name.startswith(_PRODUCTION_MODULE_PREFIXES):
            self.add(
                f"{context}: enforcement '{item}': "
                f"non-production module '{module_name}' is not allowed"
            )
            return
        if module_name not in self._modules:
            try:
                imported = importlib.import_module(module_name)
                packages = self.repo_root.resolve() / "packages"
                origin = getattr(imported, "__file__", None)
                inside_checkout = origin is not None and Path(origin).resolve().is_relative_to(
                    packages
                )
            except BaseException as exc:
                self._modules[module_name] = (
                    None,
                    f"import failed for module '{module_name}': {type(exc).__name__}: {exc}",
                )
            else:
                if not inside_checkout:
                    self._modules[module_name] = (
                        None,
                        f"module '{module_name}' has import origin {origin!r} outside "
                        f"the requested checkout's packages directory ({packages})",
                    )
                else:
                    self._modules[module_name] = (imported, None)
        imported, error = self._modules[module_name]
        if error is not None:
            self.add(f"{context}: enforcement '{item}': {error}")
            return
        try:
            present = hasattr(imported, symbol)
        except BaseException as exc:
            self.add(
                f"{context}: enforcement '{item}': attribute lookup failed for "
                f"'{module_name}:{symbol}': {type(exc).__name__}: {exc}"
            )
            return
        if not present:
            self.add(
                f"{context}: enforcement '{item}': module '{module_name}' "
                f"does not define attribute '{symbol}'"
            )

    def validate_regression(self, node: str, context: str) -> None:
        parsed = self._parse_regression(node)
        if parsed is None:
            self.add(
                f"{context}: regression '{node}' must be path::test_name under "
                "packages/factory/tests or packages/harness/tests"
            )
            return
        path_part, function_name = parsed
        inspection = self._inspect_test_file(path_part)
        if inspection.error is not None:
            self.add(f"{context}: regression '{node}': {inspection.error}")
            return
        for issue in inspection.module_issues:
            self.add(f"{context}: regression '{node}': {issue}")
        functions = inspection.functions.get((function_name,))
        if not functions:
            self.add(
                f"{context}: regression '{node}': function not found: "
                f"{function_name} in {path_part}"
            )
            return
        for function in functions:
            for issue in function.issues:
                self.add(f"{context}: regression '{node}': {issue}")
            for decorator in function.node.decorator_list:
                direct_kind = _mark_kind(decorator, inspection.aliases)
                kinds: set[str] = set()
                if direct_kind in FORBIDDEN_REGRESSION_MARKS:
                    kinds.add(direct_kind)
                kinds |= _param_mark_kinds(
                    decorator,
                    inspection.aliases,
                    inspection.assignments,
                )
                for kind in sorted(kinds):
                    if kind == "docker":
                        if direct_kind == "docker":
                            message = f"function {function_name} is marked docker"
                        else:
                            message = (
                                f"function {function_name} uses forbidden docker mark in decorator"
                            )
                        self.add(f"{context}: regression '{node}': {message}")
                    elif kind in {"skip", "skipif", "xfail"}:
                        if direct_kind == kind:
                            message = (
                                f"function {function_name} uses forbidden {kind} decorator "
                                "(skip/xfail not allowed)"
                            )
                        else:
                            message = (
                                f"function {function_name} uses forbidden {kind} mark in "
                                "decorator (skip/xfail not allowed)"
                            )
                        self.add(f"{context}: regression '{node}': {message}")

    def _resolve_test_path(self, path_part: str) -> tuple[Path | None, str | None]:
        if "\x00" in path_part:
            return None, f"test path contains NUL byte: {path_part!r}"
        if path_part.startswith("packages/factory/tests/"):
            tree_rel = "packages/factory/tests"
        elif path_part.startswith("packages/harness/tests/"):
            tree_rel = "packages/harness/tests"
        else:
            return None, f"test path is outside approved test roots: {path_part}"
        try:
            resolved_root = self.repo_root.resolve()
            resolved_path = (self.repo_root / path_part).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            return None, f"cannot resolve test path {path_part}: {exc}"
        allowed_tree = resolved_root / tree_rel
        if not resolved_path.is_relative_to(resolved_root) or not resolved_path.is_relative_to(
            allowed_tree
        ):
            return None, f"test path escapes approved test roots: {path_part}"
        return resolved_path, None

    @staticmethod
    def _parse_regression(node: str) -> tuple[str, str] | None:
        if node.count("::") != 1:
            return None
        path_part, function_name = node.split("::", 1)
        if not path_part or not function_name or not function_name.isidentifier():
            return None
        if path_part.startswith("/") or "\\" in path_part:
            return None
        pure = PurePosixPath(path_part)
        if any(part in {"", ".", ".."} for part in pure.parts):
            return None
        if not path_part.startswith(_TEST_PATH_PREFIXES) or not path_part.endswith(".py"):
            return None
        return path_part, function_name

    def _inspect_test_file(self, path_part: str) -> _TestFileInspection:
        cached = self._test_files.get(path_part)
        if cached is not None:
            return cached
        inspection = _TestFileInspection(
            error=None,
            functions={},
            module_issues=(),
            aliases=_AliasScope(),
            assignments={},
        )
        resolved_path, resolve_error = self._resolve_test_path(path_part)
        if resolve_error is not None or resolved_path is None:
            inspection.error = resolve_error or f"cannot resolve test path: {path_part}"
            self._test_files[path_part] = inspection
            return inspection
        try:
            if not resolved_path.is_file():
                inspection.error = f"file not found: {path_part}"
                self._test_files[path_part] = inspection
                return inspection
            source = resolved_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(resolved_path))
        except OSError as exc:
            inspection.error = f"cannot read file {path_part}: {exc}"
            self._test_files[path_part] = inspection
            return inspection
        except UnicodeDecodeError as exc:
            inspection.error = f"cannot decode file {path_part}: {exc}"
            self._test_files[path_part] = inspection
            return inspection
        except SyntaxError as exc:
            inspection.error = f"syntax error in {path_part}: {exc}"
            self._test_files[path_part] = inspection
            return inspection

        aliases = _scope_aliases(tree.body)
        assignments: dict[str, list[_ModuleAssignment]] = {}
        for statement in tree.body:
            _collect_module_assignments(statement, assignments)
        issues: list[str] = []
        for statement in tree.body:
            if isinstance(statement, ast.Assign):
                targets = statement.targets
                value = statement.value
            elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
                targets = [statement.target]
                value = statement.value
            else:
                continue
            if not any(
                isinstance(target, ast.Name) and target.id == "pytestmark" for target in targets
            ):
                continue
            kinds = _mark_kinds_in_spec(value, aliases, assignments)
            for kind in sorted(kinds):
                issues.append(f"module pytestmark uses forbidden {kind} marker")
        for statement in tree.body:
            _collect_node_call_issues(
                statement, aliases, aliases, issues, functions=inspection.functions
            )
        inspection.module_issues = tuple(issues)
        inspection.aliases = aliases
        inspection.assignments = assignments
        self._test_files[path_part] = inspection
        return inspection


def _empty_report(findings: list[str], declared_fixtures: set[str]) -> RatchetReport:
    return RatchetReport(
        ok=not findings,
        findings=tuple(findings),
        lesson_count=0,
        layer_counts={layer: 0 for layer in LAYERS},
        boundary_counts={boundary: 0 for boundary in BOUNDARIES},
        regression_nodes=(),
        fixtures=tuple(sorted(declared_fixtures)),
    )


class _LedgerLoader(yaml.SafeLoader):
    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._checked_mappings: set[MappingNode] = set()
        self._alias_key_marks: dict[tuple[MappingNode, int], Mark] = {}

    def compose_node(self, parent: Node | None, index: Node | int | None) -> Node:
        if isinstance(parent, MappingNode) and index is None:
            event = self.peek_event()
            if isinstance(event, AliasEvent) and event.start_mark is not None:
                # PyYAML reuses the anchored node, whose mark is the anchor's location.
                self._alias_key_marks[parent, len(parent.value)] = event.start_mark
        return super().compose_node(parent, index)

    def flatten_mapping(self, node: MappingNode) -> None:
        # Before PyYAML expands merge keys, inspect the explicit keys once.
        # Explicit keys can still override values inherited through a merge.
        if node not in self._checked_mappings:
            self._checked_mappings.add(node)
            keys: set[Any] = set()
            merge_key = object()
            for index, (key_node, _) in enumerate(node.value):
                key_mark = self._alias_key_marks.get((node, index), key_node.start_mark)
                if key_node.tag == "tag:yaml.org,2002:merge":
                    key = merge_key
                else:
                    if key_node.tag == "tag:yaml.org,2002:value" and isinstance(
                        key_node, ScalarNode
                    ):
                        key_node.tag = "tag:yaml.org,2002:str"
                    key = self.construct_object(key_node)
                try:
                    duplicate = key in keys
                except TypeError as exc:
                    raise ConstructorError(
                        "while constructing a mapping",
                        node.start_mark,
                        "found unhashable key",
                        key_mark,
                    ) from exc
                if duplicate:
                    label = "<<" if key is merge_key else key
                    raise ConstructorError(
                        "while constructing a mapping",
                        node.start_mark,
                        f"duplicate key {label!r}",
                        key_mark,
                    )
                keys.add(key)
        super().flatten_mapping(node)


def check_ratchet(repo_root: Path, ledger_path: Path | None = None) -> RatchetReport:
    repo_root = Path(repo_root)
    ledger_file = (
        Path(ledger_path) if ledger_path is not None else repo_root / "ratchet" / "lessons.yaml"
    )
    findings: list[str] = []
    seen_findings: set[str] = set()

    def add(message: str) -> None:
        if message not in seen_findings:
            seen_findings.add(message)
            findings.append(message)

    try:
        raw_text = ledger_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        add(f"ledger file cannot be read: {ledger_file}: {exc}")
        return _empty_report(findings, set())
    try:
        raw = yaml.load(raw_text, Loader=_LedgerLoader)
    except yaml.YAMLError as exc:
        add(f"ledger YAML is invalid: {exc}")
        return _empty_report(findings, set())
    if not isinstance(raw, dict):
        add("ledger must be a YAML mapping")
        return _empty_report(findings, set())

    allowed_top = {"schema_version", "held_out", "lessons"}
    for key in raw:
        if key not in allowed_top:
            add(f"unexpected top-level key: {key}")

    schema_version = raw.get("schema_version")
    if schema_version != "1":
        add(f'schema_version must be "1", got {schema_version!r}')

    declared_fixtures: set[str] = set()
    held_out = raw.get("held_out")
    for error in _held_out_errors(held_out):
        add(error)
    if isinstance(held_out, list):
        for item in held_out:
            if isinstance(item, str) and _SLUG_PATTERN.fullmatch(item):
                declared_fixtures.add(item)

    lessons_raw = raw.get("lessons")
    lessons_error = _lessons_shape_error(lessons_raw)
    if lessons_error is not None:
        add(lessons_error)
    valid_lessons: list[RatchetLesson] = []
    if isinstance(lessons_raw, list):
        for index, item in enumerate(lessons_raw):
            if not isinstance(item, dict):
                add(f"lesson {index}: must be a mapping")
                continue
            try:
                lesson = RatchetLesson.model_validate(item)
            except ValidationError as exc:
                for error in exc.errors():
                    location = ".".join(str(part) for part in error.get("loc", ()))
                    message = str(error.get("msg", "invalid value"))
                    if message.startswith("Value error, "):
                        message = message[len("Value error, ") :]
                    add(f"lesson {index}: {location}: {message}")
                continue
            valid_lessons.append(lesson)

    checker = _Checker(repo_root, add)
    lessons_by_id: dict[str, RatchetLesson] = {}
    seen_failure_classes: set[str] = set()
    for lesson in valid_lessons:
        context = f"lesson '{lesson.id}'"
        if lesson.id in lessons_by_id:
            add(f"{context}: duplicate lesson id: {lesson.id}")
        else:
            lessons_by_id[lesson.id] = lesson
        if lesson.failure_class in seen_failure_classes:
            add(f"{context}: duplicate failure_class: {lesson.failure_class}")
        else:
            seen_failure_classes.add(lesson.failure_class)
        for fixture in lesson.fixtures:
            if fixture not in declared_fixtures:
                add(f"{context}: unknown fixture '{fixture}'")
        for item in lesson.enforced_by:
            checker.validate_enforcement(item, context)
        for node in lesson.regression:
            checker.validate_regression(node, context)

    for required_id, (required_failure_class, required_layer) in REQUIRED_LESSONS.items():
        lesson = lessons_by_id.get(required_id)
        if lesson is None:
            add(f"required lesson missing: {required_id}")
            continue
        if lesson.failure_class != required_failure_class:
            add(
                f"required lesson {required_id}: failure_class "
                f"'{lesson.failure_class}' does not match required "
                f"'{required_failure_class}'"
            )
        if lesson.layer != required_layer:
            add(
                f"required lesson {required_id}: layer '{lesson.layer}' "
                f"does not match required '{required_layer}'"
            )
    for lesson in valid_lessons:
        if lesson.id not in REQUIRED_LESSONS:
            add(
                f"lesson '{lesson.id}': not listed in REQUIRED_LESSONS; "
                "code and ledger must change together under review"
            )

    layer_counts = {layer: 0 for layer in LAYERS}
    boundary_counts = {boundary: 0 for boundary in BOUNDARIES}
    for lesson in valid_lessons:
        if lesson.layer in layer_counts:
            layer_counts[lesson.layer] += 1
        if lesson.boundary in boundary_counts and lesson.boundary is not None:
            boundary_counts[lesson.boundary] += 1
    for layer in LAYERS:
        if layer_counts[layer] == 0:
            add(f"layer '{layer}' has no lessons (missing layer coverage)")

    for boundary in BOUNDARIES:
        tagged = [lesson for lesson in valid_lessons if lesson.boundary == boundary]
        if not tagged:
            add(f"boundary {boundary} has no lessons tagged")
        union_regressions = {node for lesson in tagged for node in lesson.regression}
        union_enforcements = {item for lesson in tagged for item in lesson.enforced_by}
        for node in REQUIRED_BOUNDARY_CANARIES[boundary]:
            if node not in union_regressions:
                add(f"boundary {boundary} missing required canary regression: {node}")
            checker.validate_regression(node, f"boundary {boundary} canary")
        for symbol in REQUIRED_BOUNDARY_ENFORCEMENT[boundary]:
            if symbol not in union_enforcements:
                add(f"boundary {boundary} missing required enforcement: {symbol}")

    regression_nodes = tuple(
        sorted({node for lesson in valid_lessons for node in lesson.regression})
    )
    return RatchetReport(
        ok=not findings,
        findings=tuple(findings),
        lesson_count=len(valid_lessons),
        layer_counts=layer_counts,
        boundary_counts=boundary_counts,
        regression_nodes=regression_nodes,
        fixtures=tuple(sorted(declared_fixtures)),
    )
