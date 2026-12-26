from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import (
    ModelMessage,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
    RoutingAdapter,
    call_model_structured,
)
from factory_harness.model.protocol import ModelAdapterError
from factory_harness.state.store import RunStore

RUN_ID = "20261226T120000Z-routing-a1b2c3"


class _RecordingAdapter:
    def __init__(self, outcomes: list[ModelResponse | BaseException] | None = None) -> None:
        self.outcomes = list(outcomes or [])
        self.requests: list[ModelRequest] = []
        self.log: list[str] | None = None

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self.log is not None:
            self.log.append(f"{request.model}")
        if not self.outcomes:
            return ModelResponse(content=request.model, structured={"findings": []})
        outcome = self.outcomes[min(len(self.requests) - 1, len(self.outcomes) - 1)]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _request(
    stage: str | None = "spec_gate", *, model: str = "go/primary>local/backup"
) -> ModelRequest:
    metadata: dict[str, Any] = {"run_id": RUN_ID}
    if stage is not None:
        metadata["stage"] = stage
    return ModelRequest(
        model=model,
        messages=[
            ModelMessage(role="system", content="system prompt"),
            ModelMessage(role="user", content="PROMPT_SECRET_VALUE"),
        ],
        metadata=metadata,
    )


def _router(
    primary: _RecordingAdapter,
    fallback: _RecordingAdapter,
    *,
    routes: dict[str, list[str]] | None = None,
) -> RoutingAdapter:
    return RoutingAdapter(
        routes
        or {
            "default": ["fallback/default-model"],
            "spec_gate": ["primary/spec-model", "fallback/spec-backup"],
            "planner": ["primary/planner-model"],
        },
        {"primary": primary, "fallback": fallback},
    )


def test_routing_selects_stage_chain_and_default_with_request_model_copy() -> None:
    primary = _RecordingAdapter(
        [
            ModelResponse(content="spec-a", structured={"findings": []}),
            ModelResponse(content="planner-a", structured={"findings": []}),
        ]
    )
    fallback = _RecordingAdapter([ModelResponse(content="default-b", structured={"findings": []})])
    router = _router(primary, fallback)

    original = _request("spec_gate")
    spec_response = router.complete(original)
    planner_response = router.complete(_request("planner"))
    default_response = router.complete(_request("unrouted_stage"))

    assert spec_response.content == "spec-a"
    assert planner_response.content == "planner-a"
    assert default_response.content == "default-b"
    assert [request.model for request in primary.requests] == ["spec-model", "planner-model"]
    assert [request.model for request in fallback.requests] == ["default-model"]
    assert all(
        request.metadata.get("stage") in {"spec_gate", "planner", "unrouted_stage"}
        for request in [*primary.requests, *fallback.requests]
    )
    assert original.model == "go/primary>local/backup"
    assert router.routes["spec_gate"] == ("primary/spec-model", "fallback/spec-backup")


def test_routing_attempts_targets_in_order_and_only_falls_back_on_unavailable() -> None:
    order: list[str] = []

    class _OrderedAdapter(_RecordingAdapter):
        def __init__(self, name: str, outcomes: list[ModelResponse | BaseException]) -> None:
            super().__init__(outcomes)
            self.name = name

        def complete(self, request: ModelRequest) -> ModelResponse:
            order.append(f"{self.name}:{request.model}")
            return super().complete(request)

    primary = _OrderedAdapter("primary", [ModelUnavailableError("primary overloaded")])
    fallback = _OrderedAdapter(
        "fallback", [ModelResponse(content="ok", structured={"findings": []})]
    )
    router = RoutingAdapter(
        {"spec_gate": ["primary/first", "fallback/second"]},
        {"primary": primary, "fallback": fallback},
    )

    response = router.complete(_request("spec_gate"))

    assert response.content == "ok"
    assert order == ["primary:first", "fallback:second"]
    assert [request.model for request in primary.requests] == ["first"]
    assert [request.model for request in fallback.requests] == ["second"]


def test_routing_propagates_non_availability_error_without_trying_next_target() -> None:
    primary = _RecordingAdapter([ModelAdapterError("programming failure")])
    fallback = _RecordingAdapter([ModelResponse(content="should not run")])
    router = RoutingAdapter(
        {"spec_gate": ["primary/first", "fallback/second"]},
        {"primary": primary, "fallback": fallback},
    )

    with pytest.raises(ModelAdapterError, match="programming failure"):
        router.complete(_request("spec_gate"))

    assert len(primary.requests) == 1
    assert fallback.requests == []


def test_routing_all_targets_unavailable_names_stage_and_targets_without_prompt_or_secret() -> None:
    primary = _RecordingAdapter([ModelUnavailableError("primary down")])
    fallback = _RecordingAdapter([ModelUnavailableError("fallback timeout")])
    router = RoutingAdapter(
        {"spec_gate": ["primary/first", "fallback/second"]},
        {"primary": primary, "fallback": fallback},
    )

    with pytest.raises(ModelUnavailableError) as exc:
        router.complete(_request("spec_gate"))

    message = str(exc.value)
    assert "spec_gate" in message
    assert "primary/first" in message
    assert "fallback/second" in message
    assert "fallback timeout" in message
    assert "PROMPT_SECRET_VALUE" not in message
    assert len(primary.requests) == 1
    assert len(fallback.requests) == 1


def test_routing_schema_validation_failure_does_not_fall_back_to_next_target(
    tmp_path: Path,
) -> None:
    store = RunStore(tmp_path / "state.sqlite3")
    store.create_run(RUN_ID, "demo", "live", "0.1.0")
    try:
        primary = _RecordingAdapter(
            [
                ModelResponse(
                    content='{"findings": "not-a-list"}',
                    structured={"findings": "not-a-list"},
                )
            ]
        )
        fallback = _RecordingAdapter([ModelResponse(structured={"findings": []})])
        router = _router(
            primary,
            fallback,
            routes={"spec_gate": ["primary/bad-schema", "fallback/healthy"]},
        )
        limits = LimitTracker(RunLimits(max_schema_retries=2))
        limits.begin_stage("spec_gate")
        metrics = HarnessMetrics()

        def request_builder(
            call_index: int, attempt: int, previous_error: str | None
        ) -> ModelRequest:
            return ModelRequest(
                model="primary/bad-schema>fallback/healthy",
                messages=[ModelMessage(role="user", content="PROMPT_SECRET_VALUE")],
                metadata={"stage": "spec_gate"},
            )

        def validator(structured: Any) -> dict[str, Any]:
            if not isinstance(structured, dict) or not isinstance(structured.get("findings"), list):
                raise ValueError("findings must be a list")
            return structured

        with pytest.raises(ModelOutputInvalid):
            call_model_structured(
                store=store,
                run_id=RUN_ID,
                stage="spec_gate",
                adapter=router,
                adapter_name="router",
                scenario="default",
                limits=limits,
                request_builder=request_builder,
                validator=validator,
                metrics=metrics,
            )

        assert len(primary.requests) == 3
        assert fallback.requests == []
        calls = store.list_model_calls(RUN_ID)
        assert [call["adapter"] for call in calls] == ["router", "router", "router"]
    finally:
        store.close()


@pytest.mark.parametrize(
    ("routes", "message"),
    [
        ({}, "at least one route"),
        ({"spec_gate": []}, "non-empty list"),
        ({"spec_gate": ["primary/model", "primary/model"]}, "duplicate"),
        ({"spec_gate": ["missing/model"]}, "undefined provider"),
        ({"spec_gate": ["no-slash"]}, "provider/model"),
        ({"spec_gate": ["primary/model name"]}, "whitespace"),
    ],
)
def test_routing_validates_chains_and_provider_references(
    routes: dict[str, list[str]], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        RoutingAdapter(routes, {"primary": _RecordingAdapter()})
