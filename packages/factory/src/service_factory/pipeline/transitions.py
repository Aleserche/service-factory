"""Deterministic pipeline stage transitions (no model involvement)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Transition:
    """Result of a deterministic stage transition."""

    next_stage: str | None
    status: str


def transition_after_spec_gate(*, rejected: bool) -> Transition:
    """Returns the transition after the spec gate stage."""
    if rejected:
        return Transition(next_stage=None, status="rejected_spec")
    return Transition(next_stage="planner", status="running")


def transition_after_planner(*, failed: bool) -> Transition:
    """Returns the transition after the planner stage.

    In story 1.2 a valid planner result stops at the human-gate boundary with
    the run still ``running`` (no approval row or pause state yet).
    """
    if failed:
        return Transition(next_stage=None, status="plan_failed")
    return Transition(next_stage="human_gate", status="running")


__all__ = [
    "Transition",
    "transition_after_planner",
    "transition_after_spec_gate",
]
