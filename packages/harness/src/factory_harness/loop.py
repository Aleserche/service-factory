"""Bounded multi-turn tool-using model loop for builder and repair stages."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from factory_harness.context import apply_context_budget
from factory_harness.digests import canonical_sha256
from factory_harness.economics.scope import call_scope
from factory_harness.limits import LimitTracker
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import (
    ModelAdapter,
    ModelAdapterError,
    ModelMessage,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
)
from factory_harness.redaction import Redactor
from factory_harness.stage_config import StageConfig
from factory_harness.state.store import RunStore
from factory_harness.tools import ToolExecutor, ToolRegistry
from factory_harness.trace import record_trace_event

MAX_TOOL_LOOP_OUTPUT_TOKENS = 65536


def _metric_tokens(response: ModelResponse) -> tuple[int | None, int | None]:
    """Returns token counts only when usage is recorded; None stays unavailable."""
    if response.usage is not None:
        return response.usage.input_tokens, response.usage.output_tokens
    return response.tokens_in, response.tokens_out


@dataclass(frozen=True)
class ToolLoopResult:
    """Result of a finished bounded tool loop."""

    finish_arguments: dict[str, Any]
    turns: int
    model_calls: int
    tool_calls: int
    last_call_index: int


def _extract_tool_call(raw: Any, fallback_id: str) -> tuple[str, str, Any]:
    if not isinstance(raw, dict):
        return fallback_id, "other", None
    call_id_raw = raw.get("id")
    call_id = call_id_raw if isinstance(call_id_raw, str) and call_id_raw else fallback_id
    function = raw.get("function")
    if isinstance(function, dict):
        name_raw = function.get("name")
        arguments: Any = function.get("arguments")
    else:
        name_raw = raw.get("name")
        arguments = raw.get("arguments")
    name = name_raw if isinstance(name_raw, str) and name_raw.strip() else "other"
    return call_id, name, arguments


def _build_request(
    *,
    model_alias: str,
    messages: list[ModelMessage],
    tool_schemas: list[dict[str, Any]],
    stage: str,
    run_id: str,
    turn: int,
    call_index: int,
    scenario: str,
    max_output_tokens: int,
    timeout_s: float,
) -> ModelRequest:
    request = ModelRequest(
        model=model_alias,
        messages=messages,
        response_schema=None,
        tool_schemas=tool_schemas,
        max_output_tokens=max_output_tokens,
        timeout_s=timeout_s,
        metadata={
            "run_id": run_id,
            "stage": stage,
            "attempt": turn,
            "model_call_index": call_index,
            "scenario": scenario,
        },
    )
    return request


def run_tool_loop(
    *,
    store: RunStore,
    run_id: str,
    stage: str,
    adapter: ModelAdapter,
    adapter_name: str,
    scenario: str,
    limits: LimitTracker,
    metrics: HarnessMetrics,
    redactor: Redactor,
    stage_config: StageConfig,
    model_alias: str,
    base_messages: list[ModelMessage],
    registry: ToolRegistry,
    executor: ToolExecutor,
    max_output_tokens: int = MAX_TOOL_LOOP_OUTPUT_TOKENS,
    start_call_index: int | None = None,
    start_tool_sequence: int | None = None,
    repair_cycle: int | None = None,
) -> ToolLoopResult:
    """Runs a bounded model/tool conversation until ``finish_stage`` succeeds."""

    allowlist = list(stage_config.tool_allowlist)
    if not allowlist:
        raise ValueError(f"stage {stage!r} has an empty tool allowlist")
    tool_schemas = registry.openai_schemas_for_stage(stage, allowlist)
    metrics.ensure_model_families(stage, adapter_name)
    resolved_limits = stage_config.limits.resolve(limits.limits.stages)
    available_tokens = resolved_limits.max_tokens or limits.limits.max_tokens
    max_schema_retries = limits.limits.max_schema_retries
    conversation = [message.model_copy(deep=True) for message in base_messages]
    next_tool_sequence = (
        start_tool_sequence
        if start_tool_sequence is not None
        else len(store.list_tool_calls(run_id)) + 1
    )

    turn = 0
    model_calls = 0
    executed_tool_calls = 0
    invalid_responses = 0
    last_call_index = 0
    request_reason = "initial"

    while True:
        turn += 1
        limits.check_wall_clock(stage)
        budget = apply_context_budget(
            conversation,
            available_tokens=available_tokens,
            stage=stage,
            metrics=metrics,
            tool_schemas=tool_schemas,
        )
        planned_index = (
            start_call_index + (turn - 1)
            if start_call_index is not None
            else store.next_model_call_index(run_id, stage)
        )
        if budget.compacted and budget.saved_tokens > 0:
            store.record_context_compaction_event(
                run_id,
                stage=stage,
                model_call_index=planned_index,
                before_tokens=budget.original_tokens,
                after_tokens=budget.selected_tokens,
            )
        request = _build_request(
            model_alias=model_alias,
            messages=budget.messages,
            tool_schemas=tool_schemas,
            stage=stage,
            run_id=run_id,
            turn=turn,
            call_index=planned_index,
            scenario=scenario,
            max_output_tokens=max_output_tokens,
            timeout_s=limits.limits.model_call_timeout_s,
        )
        request.timeout_s = limits.effective_timeout(request.timeout_s, stage=stage)
        request_digest = canonical_sha256(request.model_dump(mode="json", exclude={"timeout_s"}))
        call_index = int(request.metadata["model_call_index"])
        last_call_index = call_index

        cached = store.get_committed_model_response(run_id, stage, call_index, request_digest)
        if cached is not None:
            response = ModelResponse.model_validate(cached)
            limits.before_model_call(stage)
            limits.record_tokens(response.tokens_in, response.tokens_out, stage)
            limits.check_wall_clock(stage)
            measured_in, measured_out = _metric_tokens(response)
            metrics.record_model_call(
                stage,
                adapter_name,
                "cached",
                0.0,
                measured_in,
                measured_out,
            )
            model_calls += 1
        else:
            limits.before_model_call(stage)
            existing_call = store.get_model_call_by_index(run_id, stage, call_index)
            physical_reason = request_reason
            if existing_call is not None:
                if existing_call.get("status") == "committed":
                    raise ModelAdapterError(
                        f"model response cache conflict for {stage} call {call_index}"
                    )
                call_id = int(existing_call["id"])
                physical_reason = "resume_recovery"
                store.restart_model_call(
                    call_id,
                    scenario=scenario,
                    request_digest=request_digest,
                    adapter=adapter_name,
                    attempt=turn,
                )
                allocated_index = call_index
            else:
                call_id, allocated_index = store.start_model_call(
                    run_id,
                    stage,
                    scenario,
                    request_digest,
                    adapter_name,
                    attempt=turn,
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
                    "attempt": turn,
                    "event": "model_request",
                    "status": "pending",
                    "payload_digest": request_digest,
                },
                redactor=redactor,
            )

            started = time.monotonic()
            try:
                with call_scope(
                    call_id,
                    reason=physical_reason,
                    repair_cycle=repair_cycle,
                    request_digest=request_digest,
                ):
                    response = adapter.complete(request)
            except ModelUnavailableError as exc:
                duration_s = time.monotonic() - started
                duration_ms = max(0, int(round(duration_s * 1000)))
                store.fail_model_call(call_id, "model_unavailable", duration_ms)
                metrics.record_model_call(stage, adapter_name, "error", duration_s, None, None)
                metrics.record_model_error(stage, "model_unavailable")
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": stage,
                        "attempt": turn,
                        "event": "model_response",
                        "status": "error",
                        "duration_ms": duration_ms,
                        "tokens_in": 0,
                        "tokens_out": 0,
                        "error_code": "model_unavailable",
                    },
                    redactor=redactor,
                )
                raise ModelUnavailableError(str(exc)) from exc
            except Exception as exc:
                duration_s = time.monotonic() - started
                duration_ms = max(0, int(round(duration_s * 1000)))
                store.fail_model_call(call_id, "adapter_error", duration_ms)
                metrics.record_model_call(stage, adapter_name, "error", duration_s, None, None)
                metrics.record_model_error(stage, "adapter_error")
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": stage,
                        "attempt": turn,
                        "event": "model_response",
                        "status": "error",
                        "duration_ms": duration_ms,
                        "tokens_in": 0,
                        "tokens_out": 0,
                        "error_code": "adapter_error",
                    },
                    redactor=redactor,
                )
                if isinstance(exc, ModelAdapterError):
                    raise
                raise ModelAdapterError(f"model adapter error: {type(exc).__name__}") from exc

            duration_s = time.monotonic() - started
            duration_ms = max(0, int(round(duration_s * 1000)))
            raw_payload = response.model_dump(mode="json")
            redacted_payload = redactor.redact_value(raw_payload)
            response_digest = canonical_sha256(redacted_payload)
            # Keep raw tool arguments as replay authority; traces/metrics/exports stay redacted.
            store.complete_model_call(
                call_id,
                raw_payload,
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
                    "attempt": turn,
                    "event": "model_response",
                    "status": "ok",
                    "duration_ms": duration_ms,
                    "tokens_in": response.tokens_in,
                    "tokens_out": response.tokens_out,
                    "payload_digest": response_digest,
                },
                redactor=redactor,
            )
            model_calls += 1
            raw_tool_calls = list(response.tool_calls)
            model_outcome = "success" if raw_tool_calls else "invalid"
            measured_in, measured_out = _metric_tokens(response)
            metrics.record_model_call(
                stage,
                adapter_name,
                model_outcome,
                duration_s,
                measured_in,
                measured_out,
            )
            limits.record_tokens(response.tokens_in, response.tokens_out, stage)
            limits.check_wall_clock(stage)

        raw_tool_calls = list(response.tool_calls)

        if not raw_tool_calls:
            invalid_responses += 1
            if invalid_responses <= max_schema_retries:
                metrics.record_model_schema_retry(stage)
                limits.record_schema_retry(stage)
                store.record_counter_event(
                    run_id,
                    "schema_retry",
                    stage=stage,
                    model_call_index=call_index,
                    event_key=f"{stage}:{call_index}:schema_retry",
                )
                conversation.append(
                    ModelMessage(
                        role="user",
                        content=(
                            "Your previous response contained no tool calls. Return one or more "
                            f"tool calls using only: {', '.join(allowlist)}. Call finish_stage "
                            "when the stage work is complete."
                        ),
                    )
                )
                request_reason = "schema_retry"
                continue
            metrics.record_model_error(stage, "model_output_invalid")
            raise ModelOutputInvalid(
                f"{stage} response did not contain tool calls",
                error_code="model_output_invalid",
            )

        conversation.append(
            ModelMessage(
                role="assistant", content=response.content or "", tool_calls=raw_tool_calls
            )
        )
        finished = False
        finish_arguments: dict[str, Any] = {}
        for index, raw_call in enumerate(raw_tool_calls):
            call_id_text, tool_name, arguments = _extract_tool_call(
                raw_call, f"call_{turn}_{index}"
            )
            call_sequence = next_tool_sequence
            next_tool_sequence += 1
            result = executor.execute(
                tool_name,
                arguments,
                call_sequence=call_sequence,
                model_call_index=call_index,
                attempt=turn,
            )
            executed_tool_calls += 1
            conversation.append(
                ModelMessage(
                    role="tool",
                    content=json.dumps(result, ensure_ascii=False, sort_keys=True),
                    tool_call_id=call_id_text,
                    name=tool_name,
                )
            )
            if tool_name == "finish_stage" and result.get("status") == "finished":
                finished = True
                finish_arguments = dict(result)
                break
        if finished:
            return ToolLoopResult(
                finish_arguments=finish_arguments,
                turns=turn,
                model_calls=model_calls,
                tool_calls=executed_tool_calls,
                last_call_index=last_call_index,
            )
        request_reason = "tool_continuation"


__all__ = ["MAX_TOOL_LOOP_OUTPUT_TOKENS", "ToolLoopResult", "run_tool_loop"]
