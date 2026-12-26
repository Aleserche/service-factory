from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from factory_harness.digests import canonical_sha256
from factory_harness.limits import LimitExceeded, LimitTracker, RunLimits, StageLimits
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import (
    ModelMessage,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
    ScriptedAdapter,
    ScriptedFixtureMissing,
)
from factory_harness.model.calls import StructuredCallResult, call_model_structured
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.trace import TRACE_FIELDS

RUN_ID = "20261225T120000Z-example-a1b2c3"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RunStore]:
    run_store = RunStore(tmp_path / "runs" / RUN_ID / "state.sqlite3")
    run_store.create_run(
        RUN_ID,
        service_name="example-service",
        mode="scripted",
        factory_version="0.1.0",
        config={"model": {"mode": "scripted", "scenario": "default"}},
    )
    try:
        yield run_store
    finally:
        run_store.close()


class CountingAdapter:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.requests: list[ModelRequest] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        item = self.responses[index]
        if isinstance(item, BaseException):
            raise item
        return item


def _builder(
    *,
    content: str = "prompt text",
    timeout_s: float = 30.0,
    model: str = "scripted",
) -> Callable[[int, int, str | None], ModelRequest]:
    def build(call_index: int, attempt: int, previous_error: str | None) -> ModelRequest:
        messages = [ModelMessage(role="user", content=content)]
        if previous_error is not None:
            messages.append(ModelMessage(role="user", content=f"previous error: {previous_error}"))
        return ModelRequest(model=model, messages=messages, timeout_s=timeout_s)

    return build


def _validator(structured: Any) -> dict[str, Any]:
    if not isinstance(structured, dict) or not isinstance(structured.get("findings"), list):
        raise ValueError("structured output must contain findings list")
    return structured


class _CoverageInvalid(ValueError):
    error_code = "plan_coverage_invalid"


def _coverage_validator(structured: Any) -> dict[str, Any]:
    raise _CoverageInvalid("missing event pong")


def _call(
    store: RunStore,
    adapter: Any,
    *,
    limits: LimitTracker,
    metrics: HarnessMetrics | None = None,
    adapter_name: str = "scripted",
    scenario: str = "default",
    request_builder: Callable[[int, int, str | None], ModelRequest] | None = None,
    validator: Callable[[Any], Any] = _validator,
    start_call_index: int | None = None,
    redactor: Redactor | None = None,
) -> StructuredCallResult:
    return call_model_structured(
        store=store,
        run_id=RUN_ID,
        stage="spec_gate",
        adapter=adapter,
        adapter_name=adapter_name,
        scenario=scenario,
        limits=limits,
        request_builder=request_builder or _builder(),
        validator=validator,
        metrics=metrics,
        start_call_index=start_call_index,
        redactor=redactor,
    )


def _metric_value(metrics: HarnessMetrics, family: str, **labels: str) -> float:
    for sample in metrics.snapshot_summary()[family]["samples"]:
        if sample["labels"] == labels:
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family} {labels}")


def _tracker(**overrides: Any) -> LimitTracker:
    tracker = LimitTracker(RunLimits(**overrides))
    tracker.begin_stage("spec_gate")
    return tracker


def test_next_model_call_index_returns_max_plus_one_without_inserting(store: RunStore) -> None:
    assert store.next_model_call_index(RUN_ID, "spec_gate") == 1
    assert store.list_model_calls(RUN_ID) == []

    call_id, index = store.start_model_call(
        RUN_ID, "spec_gate", "default", "digest-1", "scripted", attempt=1
    )
    assert index == 1
    assert store.next_model_call_index(RUN_ID, "spec_gate") == 2
    assert store.next_model_call_index(RUN_ID, "planner") == 1
    assert len(store.list_model_calls(RUN_ID)) == 1

    store.complete_model_call(call_id, {"structured": {}}, 1, 1, "stop", 1)
    assert store.next_model_call_index(RUN_ID, "spec_gate") == 2
    assert len(store.list_model_calls(RUN_ID)) == 1


def test_schema_retry_increments_call_index_and_retries(store: RunStore) -> None:
    limits = _tracker()
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter(
        [
            ModelResponse(structured={"findings": "bad"}),
            ModelResponse(structured={}),
            ModelResponse(structured={"findings": []}, tokens_in=10, tokens_out=2),
        ]
    )

    result = _call(store, adapter, limits=limits, metrics=metrics)

    assert isinstance(result, StructuredCallResult)
    assert result.structured == {"findings": []}
    assert result.call_index == 3
    assert result.attempts == 3
    assert result.cached is False
    assert adapter.calls == 3

    calls = store.list_model_calls(RUN_ID)
    assert [call["model_call_index"] for call in calls] == [1, 2, 3]
    assert [call["attempt"] for call in calls] == [1, 2, 3]
    assert [call["status"] for call in calls] == ["committed", "committed", "committed"]
    assert all(call["adapter"] == "scripted" for call in calls)
    assert all(call["scenario"] == "default" for call in calls)
    for call in calls:
        assert call["request_digest"] == canonical_sha256(
            adapter.requests[call["model_call_index"] - 1].model_dump(
                mode="json", exclude={"timeout_s"}
            )
        )

    for index, request in enumerate(adapter.requests, start=1):
        assert request.metadata["run_id"] == RUN_ID
        assert request.metadata["stage"] == "spec_gate"
        assert request.metadata["attempt"] == index
        assert request.metadata["model_call_index"] == index
        assert request.metadata["scenario"] == "default"
        assert request.timeout_s == 30.0
    assert len(adapter.requests[0].messages) == 1
    assert len(adapter.requests[1].messages) == 2
    assert "findings" in adapter.requests[1].messages[1].content

    counters = limits.counters()
    assert counters["iterations"] == 3
    assert counters["schema_retries"] == 2
    assert counters["tokens_in"] == 10
    assert counters["tokens_out"] == 2
    assert (
        _metric_value(metrics, "factory_harness_model_schema_retries_total", stage="spec_gate")
        == 2.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_calls_total",
            stage="spec_gate",
            adapter="scripted",
            outcome="success",
        )
        == 3.0
    )


def test_schema_retry_exhaustion_raises_model_output_invalid(store: RunStore) -> None:
    limits = _tracker(max_schema_retries=2)
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter([ModelResponse(structured={"findings": "bad"})])

    with pytest.raises(ModelOutputInvalid) as exc:
        _call(store, adapter, limits=limits, metrics=metrics)

    assert "findings" in (exc.value.last_error or "")
    assert exc.value.error_code == "model_output_invalid"
    assert adapter.calls == 3
    calls = store.list_model_calls(RUN_ID)
    assert [call["model_call_index"] for call in calls] == [1, 2, 3]
    assert all(call["status"] == "committed" for call in calls)
    assert limits.counters()["schema_retries"] == 2
    assert (
        _metric_value(metrics, "factory_harness_model_schema_retries_total", stage="spec_gate")
        == 2.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="model_output_invalid",
        )
        == 1.0
    )


def test_validator_error_code_propagates_and_records_metric(store: RunStore) -> None:
    limits = _tracker(max_schema_retries=2)
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter([ModelResponse(structured={"findings": "bad"})])

    with pytest.raises(ModelOutputInvalid) as exc:
        _call(
            store,
            adapter,
            limits=limits,
            metrics=metrics,
            validator=_coverage_validator,
        )

    assert exc.value.error_code == "plan_coverage_invalid"
    assert "missing event pong" in (exc.value.last_error or "")
    assert adapter.calls == 3
    calls = store.list_model_calls(RUN_ID)
    assert [call["model_call_index"] for call in calls] == [1, 2, 3]
    assert limits.counters()["schema_retries"] == 2
    assert (
        _metric_value(metrics, "factory_harness_model_schema_retries_total", stage="spec_gate")
        == 2.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="plan_coverage_invalid",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="model_output_invalid",
        )
        == 0.0
    )


def test_zero_schema_retries_fails_after_single_invalid_response(store: RunStore) -> None:
    limits = _tracker(max_schema_retries=0)
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter([ModelResponse(structured={"findings": "bad"})])

    with pytest.raises(ModelOutputInvalid):
        _call(store, adapter, limits=limits, metrics=metrics)

    assert adapter.calls == 1
    assert len(store.list_model_calls(RUN_ID)) == 1
    assert limits.counters()["schema_retries"] == 0
    assert (
        _metric_value(metrics, "factory_harness_model_schema_retries_total", stage="spec_gate")
        == 0.0
    )


def test_provider_failure_retries_then_raises_model_unavailable(store: RunStore) -> None:
    limits = _tracker(max_schema_retries=2)
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter([ModelUnavailableError("endpoint down")])

    with pytest.raises(ModelUnavailableError) as exc:
        _call(store, adapter, limits=limits, metrics=metrics)

    assert "endpoint down" in str(exc.value)
    assert adapter.calls == 3
    calls = store.list_model_calls(RUN_ID)
    assert [call["model_call_index"] for call in calls] == [1, 2, 3]
    assert all(call["status"] == "failed" for call in calls)
    assert all(call["error_code"] == "model_unavailable" for call in calls)
    assert limits.counters()["schema_retries"] == 0
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="model_unavailable",
        )
        == 3.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_calls_total",
            stage="spec_gate",
            adapter="scripted",
            outcome="error",
        )
        == 3.0
    )

    trace = store.list_trace_events(RUN_ID)
    requests = [event for event in trace if event["event"] == "model_request"]
    responses = [event for event in trace if event["event"] == "model_response"]
    assert len(requests) == 3
    assert len(responses) == 3
    assert all(event["status"] == "pending" for event in requests)
    assert all(event["status"] == "error" for event in responses)
    assert all(event["error_code"] == "model_unavailable" for event in responses)
    assert all(isinstance(event["duration_ms"], int) for event in responses)


def test_unexpected_adapter_error_is_adapter_error_without_retry(store: RunStore) -> None:
    limits = _tracker(max_schema_retries=2)
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter([RuntimeError("unexpected transport failure")])

    with pytest.raises(RuntimeError, match="unexpected transport failure"):
        _call(store, adapter, limits=limits, metrics=metrics)

    assert adapter.calls == 1
    calls = store.list_model_calls(RUN_ID)
    assert len(calls) == 1
    assert calls[0]["status"] == "failed"
    assert calls[0]["error_code"] == "adapter_error"
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="adapter_error",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_calls_total",
            stage="spec_gate",
            adapter="scripted",
            outcome="error",
        )
        == 1.0
    )


def test_missing_scripted_fixture_is_adapter_error_without_retry(
    store: RunStore, tmp_path: Path
) -> None:
    limits = _tracker(max_schema_retries=2)
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = ScriptedAdapter(tmp_path / "empty-fixtures")

    with pytest.raises(ScriptedFixtureMissing):
        _call(store, adapter, limits=limits, metrics=metrics)

    assert limits.counters()["schema_retries"] == 0
    calls = store.list_model_calls(RUN_ID)
    assert len(calls) == 1
    assert calls[0]["status"] == "failed"
    assert calls[0]["error_code"] == "adapter_error"
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="adapter_error",
        )
        == 1.0
    )
    trace = store.list_trace_events(RUN_ID)
    responses = [event for event in trace if event["event"] == "model_response"]
    assert len(responses) == 1
    assert responses[0]["status"] == "error"
    assert responses[0]["error_code"] == "adapter_error"


def test_provider_failure_then_success_retries(store: RunStore) -> None:
    limits = _tracker()
    adapter = CountingAdapter(
        [
            ModelUnavailableError("temporary"),
            ModelResponse(structured={"findings": []}, tokens_in=4, tokens_out=1),
        ]
    )

    result = _call(store, adapter, limits=limits)

    assert result.attempts == 2
    assert result.call_index == 2
    assert result.cached is False
    calls = store.list_model_calls(RUN_ID)
    assert [(call["model_call_index"], call["status"]) for call in calls] == [
        (1, "failed"),
        (2, "committed"),
    ]


def test_cache_reuse_with_start_call_index_uses_committed_response(store: RunStore) -> None:
    limits = _tracker()
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    first_adapter = CountingAdapter(
        [ModelResponse(structured={"findings": []}, tokens_in=10, tokens_out=2)]
    )
    first = _call(store, first_adapter, limits=limits, metrics=metrics, start_call_index=1)
    assert first.cached is False
    assert first_adapter.calls == 1
    calls_before = store.list_model_calls(RUN_ID)
    trace_before = store.list_trace_events(RUN_ID)
    assert len(calls_before) == 1
    assert len(trace_before) == 2

    second_adapter = CountingAdapter([ModelResponse(structured={"findings": ["WRONG"]})])
    second = _call(store, second_adapter, limits=limits, metrics=metrics, start_call_index=1)

    assert second.cached is True
    assert second.structured == {"findings": []}
    assert second.call_index == 1
    assert second.attempts == 1
    assert second.response.structured == {"findings": []}
    assert second_adapter.calls == 0
    calls_after = store.list_model_calls(RUN_ID)
    assert len(calls_after) == 1
    assert calls_after[0]["id"] == calls_before[0]["id"]
    assert len(store.list_trace_events(RUN_ID)) == len(trace_before)
    assert limits.counters()["iterations"] == 1
    assert limits.counters()["tokens_in"] == 10
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_calls_total",
            stage="spec_gate",
            adapter="scripted",
            outcome="cached",
        )
        == 1.0
    )


def _seed_committed_invalid_response(store: RunStore) -> None:
    request = _builder(timeout_s=120.0)(1, 1, None)
    request.metadata = {
        **request.metadata,
        "run_id": RUN_ID,
        "stage": "spec_gate",
        "attempt": 1,
        "model_call_index": 1,
        "scenario": "default",
    }
    request.timeout_s = 120.0
    digest = canonical_sha256(request.model_dump(mode="json", exclude={"timeout_s"}))
    call_id, index = store.start_model_call(
        RUN_ID, "spec_gate", "default", digest, "scripted", attempt=1
    )
    assert index == 1
    store.complete_model_call(
        call_id,
        ModelResponse(structured={"findings": "bad"}).model_dump(mode="json"),
        1,
        1,
        "stop",
        5,
    )


def test_invalid_cached_response_retries_as_schema_invalid(store: RunStore) -> None:
    _seed_committed_invalid_response(store)
    limits = _tracker()
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter(
        [ModelResponse(structured={"findings": []}, tokens_in=4, tokens_out=1)]
    )

    result = _call(
        store,
        adapter,
        limits=limits,
        metrics=metrics,
        start_call_index=1,
        request_builder=_builder(timeout_s=120.0),
    )

    assert result.cached is False
    assert result.attempts == 2
    assert result.call_index == 2
    assert result.structured == {"findings": []}
    assert adapter.calls == 1
    assert len(store.list_model_calls(RUN_ID)) == 2
    assert limits.counters()["schema_retries"] == 1
    assert (
        _metric_value(metrics, "factory_harness_model_schema_retries_total", stage="spec_gate")
        == 1.0
    )


def test_invalid_cached_response_exhausted_raises_model_output_invalid(store: RunStore) -> None:
    _seed_committed_invalid_response(store)
    limits = _tracker(max_schema_retries=0)
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter([ModelResponse(structured={"findings": []})])

    with pytest.raises(ModelOutputInvalid) as exc:
        _call(
            store,
            adapter,
            limits=limits,
            metrics=metrics,
            start_call_index=1,
            request_builder=_builder(timeout_s=120.0),
        )

    assert exc.value.error_code == "model_output_invalid"
    assert adapter.calls == 0
    assert len(store.list_model_calls(RUN_ID)) == 1
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="model_output_invalid",
        )
        == 1.0
    )


def test_invalid_cached_response_exhausted_preserves_custom_error_code(store: RunStore) -> None:
    _seed_committed_invalid_response(store)
    limits = _tracker(max_schema_retries=0)
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    adapter = CountingAdapter([ModelResponse(structured={"findings": []})])

    with pytest.raises(ModelOutputInvalid) as exc:
        _call(
            store,
            adapter,
            limits=limits,
            metrics=metrics,
            validator=_coverage_validator,
            start_call_index=1,
            request_builder=_builder(timeout_s=120.0),
        )

    assert exc.value.error_code == "plan_coverage_invalid"
    assert "missing event pong" in (exc.value.last_error or "")
    assert adapter.calls == 0
    assert len(store.list_model_calls(RUN_ID)) == 1
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="plan_coverage_invalid",
        )
        == 1.0
    )
    assert (
        _metric_value(
            metrics,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="model_output_invalid",
        )
        == 0.0
    )


def test_cached_response_feedback_not_used_for_transport_retry(store: RunStore) -> None:
    limits = _tracker(max_schema_retries=2)
    adapter = CountingAdapter(
        [
            ModelUnavailableError("temporary outage"),
            ModelResponse(structured={"findings": []}),
        ]
    )

    result = _call(store, adapter, limits=limits)

    assert result.attempts == 2
    assert all(
        "previous error" not in message.content
        for request in adapter.requests
        for message in request.messages
    )


def test_model_response_is_redacted_before_persisting(store: RunStore) -> None:
    limits = _tracker()
    redactor = Redactor(secret_values=["configured-secret-value"])
    secret = "configured-secret-value"
    private_ip = "10.20.30.40"
    adapter = CountingAdapter(
        [
            ModelResponse(
                content=f"contact {private_ip} with {secret}",
                structured={
                    "findings": [
                        {
                            "message": (
                                f"Authorization: Bearer abcdef1234567890 at {private_ip} "
                                f"using {secret}"
                            )
                        }
                    ]
                },
                tokens_in=3,
                tokens_out=1,
            )
        ]
    )

    result = _call(
        store,
        adapter,
        limits=limits,
        redactor=redactor,
    )

    assert result.response.content is not None
    assert secret in result.response.content
    raw_db = store.path.read_bytes()
    wal_path = store.path.with_name(store.path.name + "-wal")
    combined = raw_db + (wal_path.read_bytes() if wal_path.exists() else b"")
    for forbidden in (secret, private_ip, "abcdef1234567890"):
        assert forbidden.encode() not in combined
    calls = store.list_model_calls(RUN_ID)
    stored = json.loads(calls[0]["response_json"])
    stored_text = json.dumps(stored)
    assert secret not in stored_text
    assert private_ip not in stored_text
    assert "abcdef1234567890" not in stored_text
    assert "[REDACTED]" in stored_text
    trace = store.list_trace_events(RUN_ID)
    response_event = [event for event in trace if event["event"] == "model_response"][0]
    assert response_event["payload_digest"] == canonical_sha256(
        redactor.redact_value(result.response.model_dump(mode="json"))
    )


def test_slow_model_call_exceeding_wall_clock_raises_limit_exceeded(store: RunStore) -> None:
    now = [0.0]
    limits = LimitTracker(
        RunLimits(max_wall_clock_s=100, stages={"spec_gate": StageLimits(max_wall_clock_s=100)}),
        clock=lambda: now[0],
    )
    limits.begin_stage("spec_gate")
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")

    class SlowAdapter:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            now[0] = 150.0
            return ModelResponse(structured={"findings": []}, tokens_in=2, tokens_out=1)

    adapter = SlowAdapter()
    with pytest.raises(LimitExceeded) as exc:
        _call(
            store,
            adapter,
            limits=limits,
            metrics=metrics,
            request_builder=_builder(timeout_s=100.0),
        )

    assert exc.value.limit_name == "wall_clock"
    assert adapter.calls == 1
    calls = store.list_model_calls(RUN_ID)
    assert len(calls) == 1
    assert calls[0]["status"] == "committed"


def test_start_call_index_controls_call_indices(store: RunStore) -> None:
    limits = _tracker()
    adapter = CountingAdapter(
        [
            ModelResponse(structured={"findings": []}),
            ModelResponse(structured={"findings": []}),
        ]
    )

    first = _call(store, adapter, limits=limits, start_call_index=1)
    second = _call(store, adapter, limits=limits, start_call_index=2)

    assert (first.call_index, second.call_index) == (1, 2)
    assert [call["model_call_index"] for call in store.list_model_calls(RUN_ID)] == [1, 2]


def test_default_call_index_uses_store_next_index(store: RunStore) -> None:
    limits = _tracker()
    adapter = CountingAdapter(
        [
            ModelResponse(structured={"findings": []}),
            ModelResponse(structured={"findings": []}),
        ]
    )

    first = _call(store, adapter, limits=limits)
    second = _call(store, adapter, limits=limits)

    assert (first.call_index, second.call_index) == (1, 2)
    assert [call["model_call_index"] for call in store.list_model_calls(RUN_ID)] == [1, 2]


def test_trace_and_metrics_exclude_prompt_and_response_bodies(store: RunStore) -> None:
    limits = _tracker()
    metrics = HarnessMetrics()
    metrics.record_stage_started("spec_gate")
    prompt_text = "PROMPT_BODY_SECRET_123"
    response_text = "RESPONSE_BODY_SECRET_456"
    response = ModelResponse(
        content=response_text,
        structured={"findings": [], "note": response_text},
        tokens_in=12,
        tokens_out=4,
        finish_reason="stop",
    )
    adapter = CountingAdapter([response])

    result = _call(
        store,
        adapter,
        limits=limits,
        metrics=metrics,
        request_builder=_builder(content=prompt_text),
    )

    assert result.response.content == response_text
    trace = store.list_trace_events(RUN_ID)
    assert [event["event"] for event in trace] == ["model_request", "model_response"]
    request_event, response_event = trace
    assert set(request_event) == set(TRACE_FIELDS)
    assert set(response_event) == set(TRACE_FIELDS)
    assert request_event["status"] == "pending"
    assert response_event["status"] == "ok"
    assert response_event["tokens_in"] == 12
    assert response_event["tokens_out"] == 4
    assert isinstance(response_event["duration_ms"], int)
    assert response_event["payload_digest"] == canonical_sha256(response.model_dump(mode="json"))
    assert request_event["payload_digest"] == store.list_model_calls(RUN_ID)[0]["request_digest"]

    serialized_trace = json.dumps(trace)
    assert prompt_text not in serialized_trace
    assert response_text not in serialized_trace
    prom_text = metrics.render_prometheus()
    metrics_json = json.dumps(metrics.snapshot_summary())
    assert prompt_text not in prom_text
    assert response_text not in prom_text
    assert prompt_text not in metrics_json
    assert response_text not in metrics_json


def test_token_limit_propagates_after_committed_call(store: RunStore) -> None:
    limits = _tracker(max_tokens=5)
    adapter = CountingAdapter(
        [ModelResponse(structured={"findings": []}, tokens_in=10, tokens_out=2)]
    )

    with pytest.raises(LimitExceeded) as exc:
        _call(store, adapter, limits=limits)

    assert exc.value.limit_name == "tokens"
    assert adapter.calls == 1
    calls = store.list_model_calls(RUN_ID)
    assert len(calls) == 1
    assert calls[0]["status"] == "committed"


def test_iteration_limit_propagates_before_call(store: RunStore) -> None:
    limits = _tracker(max_iterations=0)
    adapter = CountingAdapter([ModelResponse(structured={"findings": []})])

    with pytest.raises(LimitExceeded) as exc:
        _call(store, adapter, limits=limits)

    assert exc.value.limit_name == "iterations"
    assert adapter.calls == 0
    assert store.list_model_calls(RUN_ID) == []


def test_iteration_limit_propagates_during_schema_retry(store: RunStore) -> None:
    limits = _tracker(max_iterations=1, max_schema_retries=2)
    adapter = CountingAdapter([ModelResponse(structured={"findings": "bad"})])

    with pytest.raises(LimitExceeded) as exc:
        _call(store, adapter, limits=limits)

    assert exc.value.limit_name == "iterations"
    assert adapter.calls == 1
    calls = store.list_model_calls(RUN_ID)
    assert len(calls) == 1
    assert calls[0]["status"] == "committed"
    assert limits.counters()["schema_retries"] == 1


def test_stage_max_calls_limit_propagates_during_schema_retry(store: RunStore) -> None:
    limits = _tracker(max_schema_retries=5)
    adapter = CountingAdapter([ModelResponse(structured={"findings": "bad"})])

    with pytest.raises(LimitExceeded) as exc:
        _call(store, adapter, limits=limits)

    assert exc.value.limit_name == "iterations"
    assert adapter.calls == 3
    assert len(store.list_model_calls(RUN_ID)) == 3


def test_request_timeout_capped_by_limits(store: RunStore) -> None:
    limits = _tracker(model_call_timeout_s=7.5)
    adapter = CountingAdapter([ModelResponse(structured={"findings": []})])

    _call(
        store,
        adapter,
        limits=limits,
        request_builder=_builder(timeout_s=120.0),
    )

    assert adapter.requests[0].timeout_s == 7.5


def test_scripted_adapter_works_with_call_helper(store: RunStore, tmp_path: Path) -> None:
    fixtures_dir = tmp_path / "fixtures"
    fixture_path = fixtures_dir / "default" / "spec_gate" / "1.json"
    fixture_path.parent.mkdir(parents=True, exist_ok=True)
    fixture_path.write_text(
        json.dumps({"structured": {"findings": []}, "tokens_in": 10, "tokens_out": 2}),
        encoding="utf-8",
    )
    limits = _tracker()
    adapter = ScriptedAdapter(fixtures_dir)

    result = _call(store, adapter, limits=limits)

    assert result.structured == {"findings": []}
    assert result.call_index == 1
    assert result.attempts == 1
    assert result.cached is False
    assert result.response.tokens_in == 10
    assert result.response.tokens_out == 2
    calls = store.list_model_calls(RUN_ID)
    assert len(calls) == 1
    assert calls[0]["status"] == "committed"
    assert calls[0]["adapter"] == "scripted"
