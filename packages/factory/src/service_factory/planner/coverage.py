"""Strict exact-coverage validation for planner output against the normalized spec."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Hashable

from service_factory.planner.models import PlannerOutput
from service_factory.spec.models import NormalizedSpec


class PlanCoverageError(ValueError):
    """Raised when the plan or DoD preview does not cover the spec exactly."""

    error_code = "plan_coverage_invalid"

    def __init__(self, differences: list[str]) -> None:
        self.differences = list(differences)
        message = "plan coverage invalid: " + "; ".join(self.differences)
        super().__init__(message)


def _compare_multiset[Key: Hashable](
    expected: Counter[Key],
    actual: Counter[Key],
    *,
    describe: Callable[[Key], str],
    missing_label: str,
    extra_label: str,
    duplicate_label: str,
) -> list[str]:
    differences: list[str] = []
    for key, expected_count in expected.items():
        actual_count = actual.get(key, 0)
        label = describe(key)
        if actual_count < expected_count:
            differences.append(f"missing {missing_label} {label}")
        elif actual_count > expected_count:
            differences.append(f"duplicate {duplicate_label} {label}")
    for key in actual:
        if key not in expected:
            differences.append(f"unexpected {extra_label} {describe(key)}")
    return differences


def validate_plan_coverage(spec: NormalizedSpec, output: PlannerOutput) -> None:
    """Raises PlanCoverageError unless plan and DoD preview map the spec exactly once."""
    differences: list[str] = []
    plan = output.plan
    preview = output.dod_preview

    if plan.service_name != spec.service_name:
        differences.append(
            f"service_name mismatch: expected {spec.service_name!r}, got {plan.service_name!r}"
        )
    if plan.spec_digest != spec.spec_digest:
        differences.append(
            f"plan spec_digest mismatch: expected {spec.spec_digest!r}, got {plan.spec_digest!r}"
        )
    if preview.spec_digest != spec.spec_digest:
        differences.append(
            "DoD preview spec_digest mismatch: "
            f"expected {spec.spec_digest!r}, got {preview.spec_digest!r}"
        )

    expected_operations = Counter((op.method.upper(), op.path) for op in spec.api)
    actual_operations = Counter((op.method.upper(), op.path) for op in plan.operations)
    differences.extend(
        _compare_multiset(
            expected_operations,
            actual_operations,
            describe=lambda key: f"{key[0]} {key[1]}",
            missing_label="operation",
            extra_label="operation",
            duplicate_label="operation",
        )
    )

    expected_events = Counter((event.name, event.role, event.topic) for event in spec.events)
    actual_events = Counter((event.name, event.role, event.topic) for event in plan.events)
    differences.extend(
        _compare_multiset(
            expected_events,
            actual_events,
            describe=lambda key: f"{key[0]}",
            missing_label="event",
            extra_label="event",
            duplicate_label="event",
        )
    )

    expected_checks = Counter((check.id, check.type) for check in spec.dod)
    actual_checks = Counter((check.id, check.type) for check in preview.checks)
    differences.extend(
        _compare_multiset(
            expected_checks,
            actual_checks,
            describe=lambda key: f"{key[0]}",
            missing_label="DoD check",
            extra_label="DoD check",
            duplicate_label="DoD check",
        )
    )

    if differences:
        raise PlanCoverageError(differences)


__all__ = ["PlanCoverageError", "validate_plan_coverage"]
