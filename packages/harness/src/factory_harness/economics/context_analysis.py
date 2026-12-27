"""Deterministic per-request context breakdown and unique content-unit digests."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from factory_harness.context.budget import (
    estimate_request_tokens,
    estimate_text_tokens,
)
from factory_harness.digests import canonical_json
from factory_harness.model.protocol import ModelRequest

CONTEXT_ESTIMATOR = "char_div_4_v1"


@dataclass(frozen=True)
class ContextAnalysis:
    """Estimated context composition and salted unique-unit digests for one request."""

    component_counts: dict[str, int]
    estimated_request_tokens: int
    units: list[tuple[str, str, int]]
    estimator: str = CONTEXT_ESTIMATOR


def _unit_digest(run_id: str, kind: str, content: str) -> str:
    payload = canonical_json([run_id, "context-unit-v1", kind, content]).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def analyze_request_context(run_id: str, request: ModelRequest) -> ContextAnalysis:
    """Splits a model request into disjoint estimated context categories.

    Raw content is never returned; only salted SHA-256 digests and token estimates are
    emitted. Identical content blocks map to one digest per request.
    """

    counts: dict[str, int] = {
        "system_instructions": 0,
        "tool_definitions": 0,
        "selected_context": 0,
        "conversation_history": 0,
        "tool_results": 0,
    }
    units: dict[str, tuple[str, str, int]] = {}

    def add_unit(kind: str, content: str) -> None:
        tokens = estimate_text_tokens(content)
        counts[kind] += tokens
        if tokens <= 0:
            return
        digest = _unit_digest(run_id, kind, content)
        units.setdefault(digest, (digest, kind, tokens))

    if request.tool_schemas:
        add_unit("tool_definitions", canonical_json(request.tool_schemas))

    selected_assigned = False
    seen_assistant = False
    for message in request.messages:
        content = message.content or ""
        if message.role == "system":
            add_unit("system_instructions", content)
        elif message.role == "tool":
            add_unit("tool_results", content)
        elif message.role == "user":
            if not selected_assigned and not seen_assistant:
                add_unit("selected_context", content)
                selected_assigned = True
            else:
                add_unit("conversation_history", content)
        else:
            seen_assistant = True
            add_unit("conversation_history", content)
            if message.tool_calls:
                add_unit("conversation_history", canonical_json(message.tool_calls))

    return ContextAnalysis(
        component_counts=counts,
        estimated_request_tokens=estimate_request_tokens(request.messages, request.tool_schemas),
        units=list(units.values()),
        estimator=CONTEXT_ESTIMATOR,
    )


__all__ = ["CONTEXT_ESTIMATOR", "ContextAnalysis", "analyze_request_context"]
