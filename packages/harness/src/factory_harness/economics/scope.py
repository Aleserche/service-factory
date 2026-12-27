"""Context-local logical call and routing scope for physical request accounting."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

RETRY_REASONS = frozenset(
    {
        "initial",
        "tool_continuation",
        "schema_retry",
        "unavailable_retry",
        "resume_recovery",
        "provider_fallback",
        "unknown",
    }
)


@dataclass(frozen=True)
class EconomicScope:
    logical_call_id: int | None
    reason: str
    repair_cycle: int | None
    request_digest: str | None
    route_index: int


_CALL_SCOPE: ContextVar[EconomicScope | None] = ContextVar("factory_economics_scope", default=None)
_ROUTE_INDEX: ContextVar[int] = ContextVar("factory_economics_route_index", default=0)


@contextmanager
def call_scope(
    logical_call_id: int | None,
    *,
    reason: str = "initial",
    repair_cycle: int | None = None,
    request_digest: str | None = None,
) -> Generator[None]:
    """Associates a logical model call and retry reason with nested physical requests."""
    normalized = reason if reason in RETRY_REASONS else "unknown"
    token = _CALL_SCOPE.set(
        EconomicScope(
            logical_call_id=logical_call_id,
            reason=normalized,
            repair_cycle=repair_cycle,
            request_digest=request_digest,
            route_index=0,
        )
    )
    try:
        yield
    finally:
        _CALL_SCOPE.reset(token)


@contextmanager
def route_attempt(index: int) -> Generator[None]:
    """Marks the zero-based provider target index within a routing chain."""
    token = _ROUTE_INDEX.set(max(0, int(index)))
    try:
        yield
    finally:
        _ROUTE_INDEX.reset(token)


def current_call_scope() -> EconomicScope | None:
    scope = _CALL_SCOPE.get()
    if scope is None:
        return None
    return EconomicScope(
        logical_call_id=scope.logical_call_id,
        reason=scope.reason,
        repair_cycle=scope.repair_cycle,
        request_digest=scope.request_digest,
        route_index=_ROUTE_INDEX.get(),
    )


def current_route_index() -> int:
    return _ROUTE_INDEX.get()


__all__ = [
    "RETRY_REASONS",
    "EconomicScope",
    "call_scope",
    "current_call_scope",
    "current_route_index",
    "route_attempt",
]
