from __future__ import annotations

from service_factory.pipeline.transitions import (
    Transition,
    transition_after_approval,
    transition_after_planner,
    transition_after_release,
    transition_after_report,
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
    assert valid == Transition(next_stage="human_gate", status="paused_for_approval")


def test_transition_after_approval() -> None:
    approved = transition_after_approval(approved=True)
    assert approved == Transition(next_stage="builder", status="approved_pending_builder")

    rejected = transition_after_approval(approved=False)
    assert rejected == Transition(next_stage=None, status="rejected_by_human")


def test_release_and_report_transitions_are_deterministic_terminal_paths() -> None:
    assert transition_after_release(passed=True) == Transition(
        next_stage="dod_report", status="running"
    )
    assert transition_after_release(passed=False) == Transition(
        next_stage="dod_report", status="running"
    )
    assert transition_after_report(passed=True) == Transition(next_stage=None, status="completed")
    assert transition_after_report(passed=False) == Transition(next_stage=None, status="failed")
