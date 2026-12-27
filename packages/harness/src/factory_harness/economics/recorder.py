"""Physical provider-request recording adapter and economic binding."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, cast

from factory_harness.economics.context_analysis import analyze_request_context
from factory_harness.economics.scope import current_call_scope
from factory_harness.faults.controller import FaultInjectingAdapter
from factory_harness.model.openai_compatible import OpenAICompatibleAdapter
from factory_harness.model.opencode import OpenCodeAdapter
from factory_harness.model.protocol import (
    ModelAdapter,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
    ModelUsage,
)
from factory_harness.model.routing import RoutingAdapter
from factory_harness.model.scripted import ScriptedAdapter
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore


def _adapter_kind(adapter: object) -> str:
    if isinstance(adapter, OpenCodeAdapter):
        return "opencode"
    if isinstance(adapter, OpenAICompatibleAdapter):
        return "openai_compatible"
    if isinstance(adapter, ScriptedAdapter):
        return "scripted"
    if isinstance(adapter, RoutingAdapter):
        return "router"
    if isinstance(adapter, FaultInjectingAdapter):
        return "fault_injecting"
    return type(adapter).__name__.lower()


def _resolved_model_id(inner: object, request: ModelRequest) -> str:
    resolver = getattr(inner, "resolved_model_id", None)
    if callable(resolver):
        value = resolver(request)
        if isinstance(value, str) and value:
            return value
    model = request.model or getattr(inner, "model", "")
    return str(model) if model else "unknown"


def _optional_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _billing_status(usage: ModelUsage) -> str:
    has_value = any(
        item is not None
        for item in (
            usage.input_tokens,
            usage.output_tokens,
            usage.cached_input_tokens,
            usage.cache_write_tokens,
            usage.reasoning_tokens,
            usage.total_tokens,
            usage.provider_reported_cost,
        )
    )
    if usage.source == "scripted_fixture":
        return "fixture"
    if usage.source == "provider_reported" and has_value:
        return "measured"
    return "unknown"


@dataclass
class EconomicsRecorder:
    """Binds a run's persistent ledger and context accounting to model adapters."""

    store: RunStore
    run_id: str
    redactor: Redactor

    def bind(self, adapter: object) -> ModelAdapter:
        return _bind_adapter(adapter, self, wrap_unknown=False)


class RecordingModelAdapter:
    """Wraps one physical provider transport and records exactly one request per call."""

    def __init__(
        self,
        inner: ModelAdapter,
        recorder: EconomicsRecorder,
        *,
        provider: str,
        adapter_kind: str,
    ) -> None:
        self.inner = inner
        self.recorder = recorder
        self.provider = provider
        self.adapter_kind = adapter_kind

    def _metadata(self, request: ModelRequest) -> tuple[str, int | None, int | None, str | None]:
        stage_raw = request.metadata.get("stage")
        stage = stage_raw if isinstance(stage_raw, str) and stage_raw else "unknown"
        call_index = _optional_int(request.metadata.get("model_call_index"))
        attempt = _optional_int(request.metadata.get("attempt"))
        scenario_raw = request.metadata.get("scenario")
        scenario = scenario_raw if isinstance(scenario_raw, str) and scenario_raw else None
        return stage, call_index, attempt, scenario

    def complete(self, request: ModelRequest) -> ModelResponse:
        scope = current_call_scope()
        stage, call_index, attempt, scenario = self._metadata(request)
        raw_reason = scope.reason if scope is not None else "initial"
        fallback_index = scope.route_index if scope is not None else 0
        reason = (
            "provider_fallback"
            if fallback_index > 0 and raw_reason in {"initial", "tool_continuation"}
            else raw_reason
        )
        logical_call_id = scope.logical_call_id if scope is not None else None
        repair_cycle = scope.repair_cycle if scope is not None else None
        request_digest = scope.request_digest if scope is not None else None

        if logical_call_id is not None:
            analysis = analyze_request_context(self.recorder.run_id, request)
            self.recorder.store.record_model_context(
                self.recorder.run_id,
                logical_call_id=logical_call_id,
                stage=stage,
                model_call_index=call_index if call_index is not None else 0,
                estimated_request_tokens=analysis.estimated_request_tokens,
                component_counts=analysis.component_counts,
                units=analysis.units,
                estimator=analysis.estimator,
            )

        request_id = self.recorder.store.start_model_api_request(
            self.recorder.run_id,
            logical_call_id=logical_call_id,
            stage=stage,
            model_call_index=call_index,
            attempt=attempt,
            scenario=scenario,
            request_digest=request_digest,
            provider=self.provider,
            adapter=self.adapter_kind,
            model_id=_resolved_model_id(self.inner, request),
            reason=reason,
            fallback_index=fallback_index,
            repair_cycle=repair_cycle,
        )
        started = time.monotonic()
        try:
            response = self.inner.complete(request)
        except Exception as exc:
            duration_ms = max(0, int(round((time.monotonic() - started) * 1000)))
            unavailable = isinstance(exc, ModelUnavailableError)
            outcome = "unavailable" if unavailable else "error"
            error_code = "model_unavailable" if unavailable else "adapter_error"
            preserved_usage = getattr(exc, "usage", None)
            if isinstance(preserved_usage, ModelUsage):
                self.recorder.store.complete_model_api_request(
                    request_id,
                    request_status="failed",
                    outcome=outcome,
                    duration_ms=duration_ms,
                    finish_reason=None,
                    error_code=error_code,
                    input_tokens=preserved_usage.input_tokens,
                    output_tokens=preserved_usage.output_tokens,
                    cached_input_tokens=preserved_usage.cached_input_tokens,
                    cache_write_tokens=preserved_usage.cache_write_tokens,
                    reasoning_tokens=preserved_usage.reasoning_tokens,
                    total_tokens=preserved_usage.total_tokens,
                    total_tokens_source=preserved_usage.total_tokens_source,
                    provider_reported_cost=preserved_usage.provider_reported_cost,
                    provider_cost_currency=preserved_usage.provider_cost_currency,
                    usage_source=preserved_usage.source,
                    usage_semantics=preserved_usage.semantics,
                    billing_status=_billing_status(preserved_usage),
                )
            else:
                self.recorder.store.fail_model_api_request(
                    request_id,
                    outcome=outcome,
                    error_code=error_code,
                    duration_ms=duration_ms,
                    billing_status="unknown",
                )
            raise

        duration_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        usage = response.usage or ModelUsage(source="unavailable", semantics="unknown")
        self.recorder.store.complete_model_api_request(
            request_id,
            outcome="success",
            duration_ms=duration_ms,
            finish_reason=response.finish_reason,
            error_code=None,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_input_tokens=usage.cached_input_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            total_tokens=usage.total_tokens,
            total_tokens_source=usage.total_tokens_source,
            provider_reported_cost=usage.provider_reported_cost,
            provider_cost_currency=usage.provider_cost_currency,
            usage_source=usage.source,
            usage_semantics=usage.semantics,
            billing_status=_billing_status(usage),
        )
        return response


def _bind_adapter(
    adapter: object,
    recorder: EconomicsRecorder,
    *,
    wrap_unknown: bool,
) -> ModelAdapter:
    if isinstance(adapter, RecordingModelAdapter):
        return adapter
    if isinstance(adapter, FaultInjectingAdapter):
        adapter.inner = _bind_adapter(adapter.inner, recorder, wrap_unknown=True)
        return adapter
    if isinstance(adapter, RoutingAdapter):
        wrapped: dict[str, ModelAdapter] = {}
        for name, inner in adapter._adapters.items():
            wrapped[name] = RecordingModelAdapter(
                inner,
                recorder,
                provider=name,
                adapter_kind=_adapter_kind(inner),
            )
        adapter._adapters = wrapped
        return adapter
    if isinstance(adapter, (OpenAICompatibleAdapter, ScriptedAdapter)) or wrap_unknown:
        kind = _adapter_kind(adapter)
        return RecordingModelAdapter(
            cast(ModelAdapter, adapter),
            recorder,
            provider=kind,
            adapter_kind=kind,
        )
    return cast(ModelAdapter, adapter)


def bind_economics(
    adapter: object,
    *,
    store: RunStore,
    run_id: str,
    redactor: Redactor,
) -> ModelAdapter:
    """Binds economic accounting to real provider adapters without changing fake ones."""
    recorder = EconomicsRecorder(store=store, run_id=run_id, redactor=redactor)
    return recorder.bind(adapter)


__all__ = [
    "EconomicsRecorder",
    "RecordingModelAdapter",
    "bind_economics",
]
