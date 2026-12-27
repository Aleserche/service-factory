"""Structured model-call helper: caching, retries, limits, trace and metrics."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from factory_harness.digests import canonical_sha256
from factory_harness.economics.scope import call_scope
from factory_harness.limits import LimitTracker
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model.protocol import (
    ModelAdapter,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
)
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.trace import record_trace_event


@dataclass
class StructuredCallResult:
    """Result of a schema-validated structured model call."""

    structured: Any
    response: ModelResponse
    call_index: int
    attempts: int
    cached: bool


def _error_text(exc: Exception) -> str:
    text = str(exc).strip()
    return text or type(exc).__name__


def _metric_tokens(response: ModelResponse) -> tuple[int | None, int | None]:
    """Returns token counts only when usage is recorded; None stays unavailable."""
    if response.usage is not None:
        return response.usage.input_tokens, response.usage.output_tokens
    return response.tokens_in, response.tokens_out


def call_model_structured[T](
    *,
    store: RunStore,
    run_id: str,
    stage: str,
    adapter: ModelAdapter,
    adapter_name: str,
    scenario: str,
    limits: LimitTracker,
    request_builder: Callable[[int, int, str | None], ModelRequest],
    validator: Callable[[Any], T],
    metrics: HarnessMetrics | None = None,
    start_call_index: int | None = None,
    redactor: Redactor | None = None,
) -> StructuredCallResult:
    """Calls a model with committed-response reuse and schema retries within limits."""
    redact = redactor or Redactor()
    max_retries = limits.limits.max_schema_retries
    max_attempts = max_retries + 1
    previous_error: str | None = None
    request_reason = "initial"

    for attempt in range(1, max_attempts + 1):
        if start_call_index is not None:
            call_index = start_call_index + (attempt - 1)
        else:
            call_index = store.next_model_call_index(run_id, stage)

        request = request_builder(call_index, attempt, previous_error)
        request.metadata = {
            **request.metadata,
            "run_id": run_id,
            "stage": stage,
            "attempt": attempt,
            "model_call_index": call_index,
            "scenario": scenario,
        }
        request.timeout_s = limits.effective_timeout(request.timeout_s, stage=stage)
        request_digest = canonical_sha256(request.model_dump(mode="json", exclude={"timeout_s"}))

        cached = store.get_committed_model_response(run_id, stage, call_index, request_digest)
        if cached is not None:
            cached_response = ModelResponse.model_validate(cached)
            if metrics is not None:
                cached_in, cached_out = _metric_tokens(cached_response)
                metrics.record_model_call(
                    stage,
                    adapter_name,
                    "cached",
                    0.0,
                    cached_in,
                    cached_out,
                )
            try:
                structured = validator(cached_response.structured)
            except Exception as exc:
                last_error = redact.redact_text(_error_text(exc))
                error_code = getattr(exc, "error_code", None) or "model_output_invalid"
                if attempt < max_attempts:
                    if metrics is not None:
                        metrics.record_model_schema_retry(stage)
                    limits.record_schema_retry(stage)
                    store.record_counter_event(
                        run_id,
                        "schema_retry",
                        stage=stage,
                        model_call_index=call_index,
                        event_key=f"{stage}:{call_index}:schema_retry",
                    )
                    previous_error = last_error
                    request_reason = "schema_retry"
                    continue
                if metrics is not None:
                    metrics.record_model_error(stage, error_code)
                raise ModelOutputInvalid(last_error=last_error, error_code=error_code) from exc
            return StructuredCallResult(
                structured=structured,
                response=cached_response,
                call_index=call_index,
                attempts=attempt,
                cached=True,
            )

        limits.before_model_call(stage)
        call_id, allocated_index = store.start_model_call(
            run_id,
            stage,
            scenario,
            request_digest,
            adapter_name,
            attempt,
        )
        if allocated_index != call_index:
            raise AssertionError(
                f"allocated model_call_index {allocated_index} != expected {call_index}"
            )

        record_trace_event(
            store,
            run_id,
            {
                "stage": stage,
                "attempt": attempt,
                "event": "model_request",
                "status": "pending",
                "payload_digest": request_digest,
            },
            redactor=redact,
        )

        started = time.monotonic()
        try:
            with call_scope(
                call_id,
                reason=request_reason,
                repair_cycle=None,
                request_digest=request_digest,
            ):
                response = adapter.complete(request)
        except ModelUnavailableError as exc:
            duration_s = time.monotonic() - started
            duration_ms = max(0, int(round(duration_s * 1000)))
            message = _error_text(exc)
            store.fail_model_call(call_id, "model_unavailable", duration_ms)
            if metrics is not None:
                metrics.record_model_call(stage, adapter_name, "error", duration_s, None, None)
                metrics.record_model_error(stage, "model_unavailable")
            record_trace_event(
                store,
                run_id,
                {
                    "stage": stage,
                    "attempt": attempt,
                    "event": "model_response",
                    "status": "error",
                    "duration_ms": duration_ms,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "error_code": "model_unavailable",
                    "payload_digest": None,
                },
                redactor=redact,
            )
            if attempt < max_attempts:
                request_reason = "unavailable_retry"
                continue
            raise ModelUnavailableError(message) from exc
        except Exception:
            duration_s = time.monotonic() - started
            duration_ms = max(0, int(round(duration_s * 1000)))
            store.fail_model_call(call_id, "adapter_error", duration_ms)
            if metrics is not None:
                metrics.record_model_call(stage, adapter_name, "error", duration_s, None, None)
                metrics.record_model_error(stage, "adapter_error")
            record_trace_event(
                store,
                run_id,
                {
                    "stage": stage,
                    "attempt": attempt,
                    "event": "model_response",
                    "status": "error",
                    "duration_ms": duration_ms,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "error_code": "adapter_error",
                    "payload_digest": None,
                },
                redactor=redact,
            )
            raise

        duration_s = time.monotonic() - started
        duration_ms = max(0, int(round(duration_s * 1000)))
        redacted_payload = redact.redact_value(response.model_dump(mode="json"))
        response_digest = canonical_sha256(redacted_payload)
        store.complete_model_call(
            call_id,
            redacted_payload,
            response.tokens_in,
            response.tokens_out,
            response.finish_reason,
            duration_ms,
        )
        record_trace_event(
            store,
            run_id,
            {
                "stage": stage,
                "attempt": attempt,
                "event": "model_response",
                "status": "ok",
                "duration_ms": duration_ms,
                "tokens_in": response.tokens_in,
                "tokens_out": response.tokens_out,
                "payload_digest": response_digest,
            },
            redactor=redact,
        )
        if metrics is not None:
            measured_in, measured_out = _metric_tokens(response)
            metrics.record_model_call(
                stage,
                adapter_name,
                "success",
                duration_s,
                measured_in,
                measured_out,
            )
        limits.record_tokens(response.tokens_in, response.tokens_out, stage)
        limits.check_wall_clock(stage)

        try:
            structured = validator(response.structured)
        except Exception as exc:
            last_error = redact.redact_text(_error_text(exc))
            error_code = getattr(exc, "error_code", None) or "model_output_invalid"
            if attempt < max_attempts:
                if metrics is not None:
                    metrics.record_model_schema_retry(stage)
                limits.record_schema_retry(stage)
                store.record_counter_event(
                    run_id,
                    "schema_retry",
                    stage=stage,
                    model_call_index=call_index,
                    event_key=f"{stage}:{call_index}:schema_retry",
                )
                previous_error = last_error
                request_reason = "schema_retry"
                continue
            if metrics is not None:
                metrics.record_model_error(stage, error_code)
            raise ModelOutputInvalid(last_error=last_error, error_code=error_code) from exc

        return StructuredCallResult(
            structured=structured,
            response=response,
            call_index=call_index,
            attempts=attempt,
            cached=False,
        )

    raise ModelOutputInvalid(last_error=previous_error)


__all__ = ["StructuredCallResult", "call_model_structured"]
