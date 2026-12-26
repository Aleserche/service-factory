from __future__ import annotations

from service_factory.pipeline.transitions import (
    Transition,
    transition_after_planner,
    transition_after_spec_gate,
)


def test_transition_after_spec_gate() -> None:
    rejected = transition_after_spec_gate(rejected=True)
    assert rejected == Transition(next_stage=None, status="rejected_spec")

    passed = transition_after_spec_gate(rejected=False)
    assert passed == Transition(next_stage="planner", status="running")


def test_transition_after_planner() -> None:
    failed = transition_after_planner(failed=True)
    assert failed == Transition(next_stage=None, status="plan_failed")

    valid = transition_after_planner(failed=False)
    assert valid == Transition(next_stage="human_gate", status="running")
