"""Deterministic context token estimation and bounded conversation compaction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from factory_harness.digests import canonical_json
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model.protocol import ModelMessage


def estimate_text_tokens(text: str) -> int:
    """Deterministic token estimate: characters // 4 (minimum 1 for non-empty text)."""

    if not text:
        return 0
    return max(1, len(text) // 4)


def estimate_messages_tokens(messages: list[ModelMessage]) -> int:
    """Estimates tokens for chat messages including any tool-call payload."""

    total = 0
    for message in messages:
        total += estimate_text_tokens(message.content)
        if message.tool_calls:
            total += estimate_text_tokens(canonical_json(message.tool_calls))
    return total


def estimate_request_tokens(
    messages: list[ModelMessage],
    tool_schemas: list[dict[str, Any]] | None = None,
) -> int:
    """Estimates selected context tokens for messages plus tool schemas."""

    total = estimate_messages_tokens(messages)
    if tool_schemas:
        total += estimate_text_tokens(canonical_json(tool_schemas))
    return total


@dataclass(frozen=True)
class ContextBudgetResult:
    """Messages after optional compaction and the reported token metrics."""

    messages: list[ModelMessage]
    selected_tokens: int
    available_tokens: int
    compacted: bool
    original_tokens: int = 0
    saved_tokens: int = 0


def apply_context_budget(
    messages: list[ModelMessage],
    *,
    available_tokens: int,
    stage: str,
    metrics: HarnessMetrics,
    tool_schemas: list[dict[str, Any]] | None = None,
) -> ContextBudgetResult:
    """Compacts oldest non-system content if over budget and records context metrics."""

    working = [message.model_copy(deep=True) for message in messages]
    compacted = False
    available = max(0, available_tokens)

    def current_total() -> int:
        return estimate_request_tokens(working, tool_schemas)

    original = current_total()
    if available > 0 and current_total() > available:
        # First replace older non-system message content with a compact marker.
        protected_tail = 2
        for index in range(max(0, len(working) - protected_tail)):
            if working[index].role == "system":
                continue
            if working[index].content:
                working[index] = working[index].model_copy(update={"content": "[compacted]"})
                compacted = True
                if current_total() <= available:
                    break

    if available > 0 and current_total() > available:
        # Then truncate the longest remaining non-system message contents.
        for index in sorted(
            range(len(working)),
            key=lambda item: len(working[item].content),
            reverse=True,
        ):
            if current_total() <= available:
                break
            if working[index].role == "system" or not working[index].content:
                continue
            overflow_tokens = current_total() - available
            keep_chars = max(0, len(working[index].content) - overflow_tokens * 4)
            working[index] = working[index].model_copy(
                update={"content": working[index].content[:keep_chars]}
            )
            compacted = True

    selected = current_total()
    saved = max(0, original - selected) if compacted else 0
    if compacted:
        metrics.record_context_compaction(stage)
    metrics.record_context_selection(stage, selected=selected, available=available)
    return ContextBudgetResult(
        messages=working,
        selected_tokens=selected,
        available_tokens=available,
        compacted=compacted,
        original_tokens=original,
        saved_tokens=saved,
    )


def estimate_context_tokens(messages: list[ModelMessage]) -> int:
    """Backward-friendly alias returning the deterministic message token estimate."""

    return estimate_messages_tokens(messages)


__all__ = [
    "ContextBudgetResult",
    "apply_context_budget",
    "estimate_context_tokens",
    "estimate_messages_tokens",
    "estimate_request_tokens",
    "estimate_text_tokens",
]
