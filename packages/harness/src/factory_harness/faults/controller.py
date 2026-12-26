"""Fault-plan loader, runtime controller and fault-injecting adapter decorator."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import yaml
from pydantic import ValidationError

from factory_harness.faults.models import FaultPlan, ToolFault
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model.protocol import ModelAdapter, ModelRequest, ModelResponse
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.trace import record_trace_event


class InjectedCrash(BaseException):
    """Deterministic process-crash signal raised by test crash handlers."""


def _default_crash_handler() -> NoReturn:
    os._exit(42)


def load_fault_plan(path: str | Path, *, expected_scenario: str | None = None) -> FaultPlan:
    """Loads and validates a FaultPlan YAML file, failing closed on malformed input."""
    fault_path = Path(path)
    try:
        raw = yaml.safe_load(fault_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"fault_plan_invalid: unreadable fault plan: {fault_path.name}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"fault_plan_invalid: invalid YAML: {fault_path.name}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"fault_plan_invalid: fault plan must be a mapping: {fault_path.name}")
    try:
        plan = FaultPlan.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(
            f"fault_plan_invalid: {fault_path.name}: {exc.errors()[0]['msg']}"
        ) from exc
    if plan.scenario != fault_path.stem:
        raise ValueError(
            f"fault_plan_invalid: scenario {plan.scenario!r} does not match file {fault_path.name}"
        )
    if expected_scenario is not None and plan.scenario != expected_scenario:
        raise ValueError(
            f"fault_plan_invalid: scenario {plan.scenario!r} does not match selected "
            f"scenario {expected_scenario!r}"
        )
    return plan


class FaultController:
    """Applies deterministic model/tool faults, metrics and trace events."""

    def __init__(
        self,
        plan: FaultPlan,
        *,
        metrics: HarnessMetrics | None = None,
        crash_handler: Callable[[], NoReturn] | None = None,
    ) -> None:
        self.plan = plan
        self.metrics = metrics
        self.crash_handler = crash_handler or _default_crash_handler
        self._store: RunStore | None = None
        self._run_id: str | None = None
        self._redactor = Redactor()
        self._last_responses: dict[str, ModelResponse] = {}

    def bind(
        self,
        *,
        store: RunStore,
        run_id: str,
        redactor: Redactor | None = None,
        metrics: HarnessMetrics | None = None,
    ) -> None:
        self._store = store
        self._run_id = run_id
        if redactor is not None:
            self._redactor = redactor
        if metrics is not None:
            self.metrics = metrics

    def record_fault(
        self,
        stage: str,
        fault: str,
        *,
        tool: str | None = None,
        error_code: str | None = None,
    ) -> None:
        if self.metrics is not None:
            self.metrics.record_fault_injection(stage, fault)
        if self._store is not None and self._run_id is not None:
            record_trace_event(
                self._store,
                self._run_id,
                {
                    "stage": stage,
                    "attempt": 1,
                    "event": "fault",
                    "status": fault,
                    "tool": tool,
                    "error_code": error_code,
                },
                redactor=self._redactor,
            )

    def maybe_model_fault(self, request: ModelRequest) -> ModelResponse | None:
        """Returns a duplicated response when a model fault is due, else None."""
        stage = str(request.metadata.get("stage") or "")
        call_index = request.metadata.get("model_call_index")
        if not isinstance(call_index, int) or isinstance(call_index, bool):
            return None
        for fault in self.plan.model_faults:
            if fault.stage != stage or fault.call_index != call_index:
                continue
            previous = self._last_responses.get(stage)
            if previous is None:
                previous = self._load_previous_response(stage, call_index)
                if previous is not None:
                    self._last_responses[stage] = previous
            if previous is None:
                return None
            self.record_fault(stage, "duplicate_response")
            return previous.model_copy(deep=True)
        return None

    def _load_previous_response(self, stage: str, call_index: int) -> ModelResponse | None:
        if self._store is None or self._run_id is None:
            return None
        previous_row: dict[str, Any] | None = None
        for row in self._store.list_model_calls(self._run_id):
            if (
                row.get("stage") != stage
                or row.get("status") != "committed"
                or not isinstance(row.get("response_json"), str)
                or int(row.get("model_call_index") or 0) >= call_index
            ):
                continue
            if previous_row is None or int(row.get("model_call_index") or 0) > int(
                previous_row.get("model_call_index") or 0
            ):
                previous_row = row
        if previous_row is None:
            return None
        try:
            raw = json.loads(str(previous_row["response_json"]))
            return ModelResponse.model_validate(raw)
        except ValueError, TypeError:
            return None

    def remember_response(self, stage: str, response: ModelResponse) -> None:
        self._last_responses[stage] = response.model_copy(deep=True)

    def before_tool_execute(
        self,
        *,
        stage: str,
        tool_name: str,
        row_id: int,
        was_existing: bool,
    ) -> dict[str, Any] | None:
        """May return a transient structured error or crash before execution."""
        for fault in self._matching(stage, tool_name):
            if fault.kind != "transient_failure":
                continue
            prior = self._prior_transient_failures(stage, tool_name, fault.error_code)
            if prior < fault.failures:
                self.record_fault(
                    stage,
                    "transient_failure",
                    tool=tool_name,
                    error_code=fault.error_code,
                )
                return {
                    "ok": False,
                    "error": {"code": fault.error_code, "message": fault.message},
                }
        self._maybe_crash(
            "before_execute",
            stage=stage,
            tool_name=tool_name,
            row_id=row_id,
            was_existing=was_existing,
        )
        return None

    def after_tool_side_effect(
        self,
        *,
        stage: str,
        tool_name: str,
        row_id: int,
        was_existing: bool,
    ) -> None:
        self._maybe_crash(
            "after_side_effect",
            stage=stage,
            tool_name=tool_name,
            row_id=row_id,
            was_existing=was_existing,
        )

    def after_tool_commit(
        self,
        *,
        stage: str,
        tool_name: str,
        row_id: int,
        was_existing: bool,
    ) -> None:
        self._maybe_crash(
            "after_commit",
            stage=stage,
            tool_name=tool_name,
            row_id=row_id,
            was_existing=was_existing,
        )

    def is_retryable_error(self, stage: str, tool_name: str, error_code: str) -> bool:
        return any(
            fault.kind == "transient_failure"
            and fault.stage == stage
            and fault.tool == tool_name
            and fault.error_code == error_code
            for fault in self.plan.tool_faults
        )

    def _matching(self, stage: str, tool_name: str) -> tuple[ToolFault, ...]:
        return tuple(
            fault
            for fault in self.plan.tool_faults
            if fault.stage == stage and fault.tool == tool_name
        )

    def _prior_transient_failures(self, stage: str, tool_name: str, error_code: str) -> int:
        if self._store is None or self._run_id is None:
            return 0
        count = 0
        for event in self._store.list_trace_events(self._run_id):
            if (
                event.get("event") == "fault"
                and event.get("stage") == stage
                and event.get("tool") == tool_name
                and event.get("status") == "transient_failure"
                and event.get("error_code") == error_code
            ):
                count += 1
        return count

    def _tool_occurrence(self, stage: str, tool_name: str, row_id: int) -> int:
        if self._store is None or self._run_id is None:
            return 1
        count = sum(
            1
            for row in self._store.list_tool_calls(self._run_id)
            if row.get("stage") == stage
            and row.get("tool_name") == tool_name
            and int(row.get("id") or 0) <= row_id
        )
        return max(1, count)

    def _maybe_crash(
        self,
        phase: str,
        *,
        stage: str,
        tool_name: str,
        row_id: int,
        was_existing: bool,
    ) -> None:
        if was_existing:
            return
        occurrence = self._tool_occurrence(stage, tool_name, row_id)
        for fault in self._matching(stage, tool_name):
            if fault.kind != "crash" or fault.phase != phase:
                continue
            if occurrence != fault.occurrence:
                continue
            self.record_fault(stage, f"crash_{phase}", tool=tool_name)
            self.crash_handler()


class FaultInjectingAdapter:
    """Decorator over any ModelAdapter that injects deterministic model faults."""

    def __init__(self, inner: ModelAdapter, controller: FaultController) -> None:
        self.inner = inner
        self.fault_controller = controller

    def complete(self, request: ModelRequest) -> ModelResponse:
        duplicate = self.fault_controller.maybe_model_fault(request)
        if duplicate is not None:
            return duplicate
        response = self.inner.complete(request)
        self.fault_controller.remember_response(str(request.metadata.get("stage") or ""), response)
        return response


def bind_fault_controller(
    adapter: object,
    *,
    store: RunStore,
    run_id: str,
    redactor: Redactor,
    metrics: HarnessMetrics,
) -> FaultController | None:
    """Attaches durable trace/metrics sinks to a wrapped adapter's controller."""
    controller = getattr(adapter, "fault_controller", None)
    if isinstance(controller, FaultController):
        controller.bind(store=store, run_id=run_id, redactor=redactor, metrics=metrics)
        return controller
    return None


__all__ = [
    "FaultController",
    "FaultInjectingAdapter",
    "InjectedCrash",
    "bind_fault_controller",
    "load_fault_plan",
]
