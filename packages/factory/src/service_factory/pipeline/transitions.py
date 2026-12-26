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


def transition_after_planner(*, failed: bool = False) -> Transition:
    """Returns the transition after the planner stage.

    A valid planner result pauses at the non-LLM human gate with status
    ``paused_for_approval`` until a human decision is recorded.
    """
    if failed:
        return Transition(next_stage=None, status="plan_failed")
    return Transition(next_stage="human_gate", status="paused_for_approval")


def transition_after_approval(*, approved: bool) -> Transition:
    """Returns the transition after a human approval decision."""
    if approved:
        return Transition(next_stage="builder", status="approved_pending_builder")
    return Transition(next_stage=None, status="rejected_by_human")


def transition_after_builder() -> Transition:
    """Returns the transition after a successful builder stage."""
    return Transition(next_stage="verifier_repair", status="running")


def transition_after_verifier(*, passed: bool) -> Transition:
    """Returns the transition after deterministic verifier gates and repairs."""
    if passed:
        return Transition(next_stage="release_verify", status="running")
    return Transition(next_stage=None, status="failed")


def transition_after_release(*, passed: bool) -> Transition:
    """Returns the transition after release_verify; both outcomes reach dod_report."""
    del passed
    return Transition(next_stage="dod_report", status="running")


def transition_after_report(*, passed: bool) -> Transition:
    """Returns the terminal transition after dod_report."""
    if passed:
        return Transition(next_stage=None, status="completed")
    return Transition(next_stage=None, status="failed")


__all__ = [
    "Transition",
    "transition_after_approval",
    "transition_after_builder",
    "transition_after_planner",
    "transition_after_release",
    "transition_after_report",
    "transition_after_spec_gate",
    "transition_after_verifier",
]
