"""Tool ledger executor: validation, idempotency, confinement errors, trace and metrics."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_harness.digests import canonical_sha256, sha256_bytes
from factory_harness.limits import LimitTracker
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.tools.contract import (
    PathConfinementError,
    ProtectedFileViolation,
    ToolContext,
    ToolError,
    ToolExecutionError,
    ToolRegistry,
)
from factory_harness.tools.policy import WorkspacePolicy, protected_file_map
from factory_harness.tools.workspace import is_writable_path, normalize_workspace_path
from factory_harness.trace import record_trace_event


def _parse_arguments(arguments: Any) -> Any:
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except json.JSONDecodeError:
            return None
    return arguments


def _stored_result(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row or not row.get("result_json"):
        return {}
    try:
        parsed = json.loads(str(row["result_json"]))
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


@dataclass
class ToolExecutor:
    """Executes one tool call at a time through the two-transaction ledger protocol."""

    registry: ToolRegistry
    store: RunStore
    run_id: str
    stage: str
    limits: LimitTracker
    metrics: HarnessMetrics
    redactor: Redactor
    workspace: Path
    policy: WorkspacePolicy
    allowlist: list[str]
    fault_controller: Any | None = None

    def execute(
        self,
        tool_name: str,
        arguments: Any,
        *,
        call_sequence: int,
        model_call_index: int = 0,
        attempt: int = 1,
    ) -> dict[str, Any]:
        """Validates and executes one tool call, returning its structured result."""

        self.limits.record_tool_call(self.stage)
        started = time.monotonic()
        parsed = _parse_arguments(arguments)
        digest_value: Any = parsed if parsed is not None else {"raw": str(arguments)}
        input_digest = canonical_sha256({"tool": tool_name, "arguments": digest_value})
        sequence_key = canonical_sha256(
            [self.run_id, self.stage, tool_name, input_digest, call_sequence]
        )

        try:
            spec = self.registry.validate_call(
                stage=self.stage,
                allowlist=self.allowlist,
                name=tool_name,
                arguments=parsed,
            )
        except ToolError as exc:
            return self._record_rejected(
                tool_name=tool_name,
                arguments=digest_value,
                exc=exc,
                input_digest=input_digest,
                idempotency_key=sequence_key,
                model_call_index=model_call_index,
                attempt=attempt,
                started=started,
            )

        action_key = canonical_sha256({"tool": tool_name, "arguments": parsed})
        if spec.side_effect_class == "side_effectful":
            idempotency_key = canonical_sha256([self.run_id, self.stage, tool_name, action_key])
        else:
            idempotency_key = canonical_sha256(
                [self.run_id, self.stage, tool_name, action_key, call_sequence]
            )

        existing = self.store.get_tool_call_by_idempotency_key(self.run_id, idempotency_key)
        if existing is not None:
            return self._handle_existing(
                existing=existing,
                tool_name=tool_name,
                parsed=parsed,
                input_digest=input_digest,
                idempotency_key=idempotency_key,
                model_call_index=model_call_index,
                attempt=attempt,
                started=started,
                call_sequence=call_sequence,
            )

        row_id = self.store.start_tool_call(
            self.run_id,
            self.stage,
            tool_name,
            action_key,
            idempotency_key,
            input_digest,
        )
        self._trace_call(
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
            attempt=attempt,
            status="pending",
        )
        return self._run_handler(
            row_id=row_id,
            spec_name=tool_name,
            parsed=parsed,
            idempotency_key=idempotency_key,
            model_call_index=model_call_index,
            attempt=attempt,
            started=started,
            call_sequence=call_sequence,
            was_existing=False,
        )

    def _failed_attempt(self, tool_name: str, idempotency_key: str, error_code: str) -> int:
        latest = 0
        for event in self.store.list_trace_events(self.run_id):
            if (
                event.get("event") == "tool_result"
                and event.get("tool") == tool_name
                and event.get("idempotency_key") == idempotency_key
                and event.get("error_code") == error_code
                and event.get("status") == "error"
            ):
                latest = max(latest, int(event.get("attempt") or 0))
        return latest

    def _handle_existing(
        self,
        *,
        existing: dict[str, Any],
        tool_name: str,
        parsed: Any,
        input_digest: str,
        idempotency_key: str,
        model_call_index: int,
        attempt: int,
        started: float,
        call_sequence: int,
    ) -> dict[str, Any]:
        status = str(existing.get("status"))
        if status == "committed":
            result = _stored_result(existing)
            duration_s = time.monotonic() - started
            self.metrics.record_tool_call(self.stage, tool_name, "duplicate", duration_s)
            self.metrics.record_duplicate_suppression(self.stage, tool_name)
            self._trace_call(
                tool_name=tool_name,
                idempotency_key=idempotency_key,
                input_digest=input_digest,
                attempt=attempt,
                status="duplicate",
            )
            self._trace_result(
                tool_name=tool_name,
                idempotency_key=idempotency_key,
                attempt=attempt,
                status="duplicate",
                duration_s=duration_s,
                result=result,
            )
            return result

        if status == "pending":
            self.metrics.record_pending_reconciliation(self.stage, tool_name)
            reconciled = self._reconcile_pending(
                existing=existing,
                tool_name=tool_name,
                parsed=parsed,
                idempotency_key=idempotency_key,
                attempt=attempt,
                started=started,
            )
            if reconciled is not None:
                return reconciled
            self._trace_call(
                tool_name=tool_name,
                idempotency_key=idempotency_key,
                input_digest=input_digest,
                attempt=attempt,
                status="pending",
            )
            return self._run_handler(
                row_id=int(existing["id"]),
                spec_name=tool_name,
                parsed=parsed,
                idempotency_key=idempotency_key,
                model_call_index=model_call_index,
                attempt=attempt,
                started=started,
                call_sequence=call_sequence,
                was_existing=True,
            )

        error_code = str(existing.get("error_code") or "")
        if (
            status == "failed"
            and self.fault_controller is not None
            and self.fault_controller.is_retryable_error(self.stage, tool_name, error_code)
            and attempt > self._failed_attempt(tool_name, idempotency_key, error_code)
        ):
            self._trace_call(
                tool_name=tool_name,
                idempotency_key=idempotency_key,
                input_digest=input_digest,
                attempt=attempt,
                status="pending",
            )
            return self._run_handler(
                row_id=int(existing["id"]),
                spec_name=tool_name,
                parsed=parsed,
                idempotency_key=idempotency_key,
                model_call_index=model_call_index,
                attempt=attempt,
                started=started,
                call_sequence=call_sequence,
                was_existing=True,
            )

        error_result = _stored_result(existing)
        if not error_result:
            error_result = {
                "ok": False,
                "error": {
                    "code": existing.get("error_code") or "tool_failed",
                    "message": "previous tool call failed",
                },
            }
        duration_s = time.monotonic() - started
        self.metrics.record_tool_call(self.stage, tool_name, "error", duration_s)
        self._trace_call(
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
            attempt=attempt,
            status="error",
        )
        self._trace_result(
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            attempt=attempt,
            status="error",
            duration_s=duration_s,
            result=error_result,
            error_code=str(existing.get("error_code") or "tool_failed"),
        )
        return error_result

    def _reconcile_pending(
        self,
        *,
        existing: dict[str, Any],
        tool_name: str,
        parsed: Any,
        idempotency_key: str,
        attempt: int,
        started: float,
    ) -> dict[str, Any] | None:
        if tool_name != "write_file" or not isinstance(parsed, dict):
            return None
        raw_path = parsed.get("path")
        content = parsed.get("content")
        if not isinstance(raw_path, str) or not isinstance(content, str):
            return None
        try:
            relative, path = normalize_workspace_path(self.workspace, raw_path)
        except PathConfinementError:
            return None
        if relative == ".factory" or relative.startswith(".factory/"):
            return None
        if relative in protected_file_map(self.policy):
            return None
        if not is_writable_path(relative, self.policy):
            return None
        data = content.encode("utf-8")
        if not path.is_file() or path.is_symlink():
            return None
        try:
            actual = sha256_bytes(path.read_bytes())
        except OSError:
            return None
        expected = sha256_bytes(data)
        if actual != expected:
            return None
        result = {"path": relative, "sha256": expected, "bytes": len(data)}
        self.store.complete_tool_call(int(existing["id"]), result)
        duration_s = time.monotonic() - started
        self.metrics.record_tool_call(self.stage, tool_name, "success", duration_s)
        self._trace_result(
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            attempt=attempt,
            status="reconciled",
            duration_s=duration_s,
            result=result,
        )
        return result

    def _run_handler(
        self,
        *,
        row_id: int,
        spec_name: str,
        parsed: Any,
        idempotency_key: str,
        model_call_index: int,
        attempt: int,
        started: float,
        call_sequence: int,
        was_existing: bool,
    ) -> dict[str, Any]:
        del model_call_index
        spec = self.registry.spec_for_stage(spec_name, self.stage)
        context = ToolContext(
            run_id=self.run_id,
            stage=self.stage,
            workspace=self.workspace.resolve(),
            policy=self.policy,
            call_sequence=call_sequence,
        )
        if self.fault_controller is not None:
            injected = self.fault_controller.before_tool_execute(
                stage=self.stage,
                tool_name=spec_name,
                row_id=row_id,
                was_existing=was_existing,
            )
            if injected is not None:
                duration_s = time.monotonic() - started
                error_result = self.redactor.redact_value(injected)
                error_code = str(
                    error_result.get("error", {}).get("code") or "injected_tool_failure"
                )
                self.store.fail_tool_call(row_id, error_code, error_result)
                self.metrics.record_tool_call(self.stage, spec_name, "error", duration_s)
                self._trace_result(
                    tool_name=spec_name,
                    idempotency_key=idempotency_key,
                    attempt=attempt,
                    status="error",
                    duration_s=duration_s,
                    result=error_result,
                    error_code=error_code,
                )
                return error_result
        try:
            raw_result = spec.handler(context, parsed)
        except ProtectedFileViolation as exc:
            duration_s = time.monotonic() - started
            error_result = self.redactor.redact_value(exc.to_result())
            self.store.fail_tool_call(row_id, exc.error_code, error_result)
            self.metrics.record_tool_call(self.stage, spec_name, "rejected", duration_s)
            self._trace_result(
                tool_name=spec_name,
                idempotency_key=idempotency_key,
                attempt=attempt,
                status="error",
                duration_s=duration_s,
                result=error_result,
                error_code=exc.error_code,
            )
            raise
        except ToolError as exc:
            duration_s = time.monotonic() - started
            error_result = self.redactor.redact_value(exc.to_result())
            self.store.fail_tool_call(row_id, exc.error_code, error_result)
            self.metrics.record_tool_call(self.stage, spec_name, "rejected", duration_s)
            self._trace_result(
                tool_name=spec_name,
                idempotency_key=idempotency_key,
                attempt=attempt,
                status="error",
                duration_s=duration_s,
                result=error_result,
                error_code=exc.error_code,
            )
            return error_result
        except Exception as exc:
            duration_s = time.monotonic() - started
            wrapped = ToolExecutionError(f"{spec_name} failed: {type(exc).__name__}")
            error_result = self.redactor.redact_value(wrapped.to_result())
            self.store.fail_tool_call(row_id, wrapped.error_code, error_result)
            self.metrics.record_tool_call(self.stage, spec_name, "error", duration_s)
            self._trace_result(
                tool_name=spec_name,
                idempotency_key=idempotency_key,
                attempt=attempt,
                status="error",
                duration_s=duration_s,
                result=error_result,
                error_code=wrapped.error_code,
            )
            return error_result

        result = self.redactor.redact_value(raw_result)
        if not isinstance(result, dict):
            result = {"value": result}
        if self.fault_controller is not None:
            self.fault_controller.after_tool_side_effect(
                stage=self.stage,
                tool_name=spec_name,
                row_id=row_id,
                was_existing=was_existing,
            )
        self.store.complete_tool_call(row_id, result)
        if self.fault_controller is not None:
            self.fault_controller.after_tool_commit(
                stage=self.stage,
                tool_name=spec_name,
                row_id=row_id,
                was_existing=was_existing,
            )
        duration_s = time.monotonic() - started
        self.metrics.record_tool_call(self.stage, spec_name, "success", duration_s)
        self._trace_result(
            tool_name=spec_name,
            idempotency_key=idempotency_key,
            attempt=attempt,
            status="ok",
            duration_s=duration_s,
            result=result,
        )
        return result

    def _record_rejected(
        self,
        *,
        tool_name: str,
        arguments: Any,
        exc: ToolError,
        input_digest: str,
        idempotency_key: str,
        model_call_index: int,
        attempt: int,
        started: float,
    ) -> dict[str, Any]:
        del arguments, model_call_index
        action_key = canonical_sha256({"tool": tool_name, "raw": input_digest})
        row_id = self.store.start_tool_call(
            self.run_id,
            self.stage,
            tool_name or "other",
            action_key,
            idempotency_key,
            input_digest,
        )
        self._trace_call(
            tool_name=tool_name or "other",
            idempotency_key=idempotency_key,
            input_digest=input_digest,
            attempt=attempt,
            status="pending",
        )
        duration_s = time.monotonic() - started
        error_result = self.redactor.redact_value(exc.to_result())
        self.store.fail_tool_call(row_id, exc.error_code, error_result)
        self.metrics.record_tool_call(self.stage, tool_name, "rejected", duration_s)
        self._trace_result(
            tool_name=tool_name or "other",
            idempotency_key=idempotency_key,
            attempt=attempt,
            status="error",
            duration_s=duration_s,
            result=error_result,
            error_code=exc.error_code,
        )
        return error_result

    def _trace_call(
        self,
        *,
        tool_name: str,
        idempotency_key: str,
        input_digest: str,
        attempt: int,
        status: str,
    ) -> None:
        record_trace_event(
            self.store,
            self.run_id,
            {
                "stage": self.stage,
                "attempt": attempt,
                "event": "tool_call",
                "status": status,
                "tool": tool_name,
                "idempotency_key": idempotency_key,
                "payload_digest": input_digest,
            },
            redactor=self.redactor,
        )

    def _trace_result(
        self,
        *,
        tool_name: str,
        idempotency_key: str,
        attempt: int,
        status: str,
        duration_s: float,
        result: dict[str, Any],
        error_code: str | None = None,
    ) -> None:
        record_trace_event(
            self.store,
            self.run_id,
            {
                "stage": self.stage,
                "attempt": attempt,
                "event": "tool_result",
                "status": status,
                "duration_ms": max(0, int(round(duration_s * 1000))),
                "tool": tool_name,
                "idempotency_key": idempotency_key,
                "error_code": error_code,
                "payload_digest": canonical_sha256(result),
            },
            redactor=self.redactor,
        )


__all__ = ["ToolExecutor"]
