"""Stage-aware routing adapter with ordered availability fallback."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from factory_harness.economics.scope import route_attempt
from factory_harness.model.protocol import (
    ModelAdapter,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
)


def _parse_target(stage: str, target: object) -> tuple[str, str]:
    if not isinstance(target, str) or not target:
        raise ValueError(f"route {stage} targets must be non-empty provider/model strings")
    if any(character.isspace() for character in target) or "," in target or ">" in target:
        raise ValueError(
            f"route {stage} target {target!r} must not contain whitespace, comma or '>'"
        )
    if "/" not in target:
        raise ValueError(f"route {stage} target {target!r} must be provider/model")
    provider, model = target.split("/", 1)
    if not provider or not model:
        raise ValueError(f"route {stage} target {target!r} must be provider/model")
    return provider, model


class RoutingAdapter:
    """Routes model calls per stage across ordered provider/model chains."""

    def __init__(
        self,
        routes: Mapping[str, Sequence[str]],
        adapters: Mapping[str, ModelAdapter],
        *,
        default_route: str = "default",
    ) -> None:
        if not routes:
            raise ValueError("routing requires at least one route chain")
        self._adapters: dict[str, ModelAdapter] = dict(adapters)
        self._default_route = default_route
        validated: dict[str, tuple[str, ...]] = {}
        for stage, targets in routes.items():
            if not isinstance(stage, str) or not stage.strip():
                raise ValueError("route names must be non-empty strings")
            if isinstance(targets, str) or not targets:
                raise ValueError(
                    f"route {stage} must be a non-empty list of provider/model targets"
                )
            chain: list[str] = []
            for target in targets:
                provider, _model = _parse_target(stage, target)
                if provider not in self._adapters:
                    raise ValueError(
                        f"route {stage} target {target!r} references undefined provider "
                        f"{provider!r}"
                    )
                if target in chain:
                    raise ValueError(f"route {stage} contains duplicate target {target!r}")
                chain.append(target)
            validated[stage] = tuple(chain)
        self._routes = validated

    @property
    def routes(self) -> dict[str, tuple[str, ...]]:
        """Returns the validated route chains keyed by stage."""
        return dict(self._routes)

    def _select_chain(self, request: ModelRequest) -> tuple[str, tuple[str, ...]]:
        raw_stage = request.metadata.get("stage")
        stage = raw_stage if isinstance(raw_stage, str) and raw_stage else "unknown"
        chain = self._routes.get(stage)
        if chain is None:
            chain = self._routes.get(self._default_route)
        if chain is None:
            raise ModelUnavailableError(
                f"no model route configured for stage {stage!r} and no default route exists"
            )
        return stage, chain

    def complete(self, request: ModelRequest) -> ModelResponse:
        stage, chain = self._select_chain(request)
        last_error: ModelUnavailableError | None = None
        for index, target in enumerate(chain):
            provider, model = target.split("/", 1)
            target_request = request.model_copy(update={"model": model})
            try:
                with route_attempt(index):
                    return self._adapters[provider].complete(target_request)
            except ModelUnavailableError as exc:
                last_error = exc
                continue
        message = f"all model routes failed for stage {stage}: {', '.join(chain)}"
        if last_error is not None and str(last_error).strip():
            message += f" (last error: {str(last_error).strip()})"
        raise ModelUnavailableError(message) from last_error


__all__ = ["RoutingAdapter"]
