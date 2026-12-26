"""Canonical harness self-metrics catalog: names, types, bounded labels, baseline families."""

from __future__ import annotations

from dataclasses import dataclass

PREFIX = "factory_harness_"


@dataclass(frozen=True)
class MetricFamilySpec:
    name: str
    kind: str
    labels: tuple[str, ...]
    description: str
    unit: str = ""


# Bounded label value sets (unknown runtime values fall back to "other").
STAGES: tuple[str, ...] = (
    "spec_gate",
    "planner",
    "human_gate",
    "builder",
    "verifier_repair",
    "release_verify",
    "dod_report",
)
MODEL_STAGES: tuple[str, ...] = ("spec_gate", "planner", "builder", "verifier_repair")
STAGE_LABEL_VALUES = (*STAGES, "other")

MODES = ("scripted", "live")
MODE_LABEL_VALUES = (*MODES, "other")

FLOW_OUTCOMES = ("pass", "fail", "rejected", "limit_exceeded", "error")
FLOW_OUTCOME_LABEL_VALUES = (*FLOW_OUTCOMES, "other")

RUN_OUTCOMES = (
    "completed",
    "rejected_spec",
    "plan_failed",
    "rejected_by_human",
    "approved_pending_builder",
    "failed",
    "limit_exceeded",
)
RUN_OUTCOME_LABEL_VALUES = (*RUN_OUTCOMES, "other")

MODEL_CALL_OUTCOMES = ("success", "error", "invalid", "cached")
MODEL_CALL_OUTCOME_LABEL_VALUES = (*MODEL_CALL_OUTCOMES, "other")

ADAPTERS = ("scripted", "openai_compatible", "opencode", "fault_injecting", "router")
ADAPTER_LABEL_VALUES = (*ADAPTERS, "other")

MODEL_ERROR_CODES = (
    "model_unavailable",
    "model_output_invalid",
    "plan_coverage_invalid",
    "semantic_review_invalid",
    "adapter_error",
)
MODEL_ERROR_STATUS_LABEL_VALUES = (*MODEL_ERROR_CODES, "other")

LIMIT_NAMES = (
    "iterations",
    "tool_calls",
    "tokens",
    "wall_clock",
    "repair_attempts",
    "schema_retries",
    "cost",
)
LIMIT_LABEL_VALUES = (*LIMIT_NAMES, "other")

TOKEN_DIRECTIONS = ("input", "output")
TOKEN_DIRECTION_LABEL_VALUES = (*TOKEN_DIRECTIONS, "other")

CONTEXT_KINDS = ("selected", "available")
CONTEXT_KIND_LABEL_VALUES = (*CONTEXT_KINDS, "other")

DECISIONS = ("yes", "no")
DECISION_LABEL_VALUES = (*DECISIONS, "other")

FAULTS = (
    "duplicate_response",
    "transient_failure",
    "crash_before_execute",
    "crash_after_side_effect",
    "crash_after_commit",
)
FAULT_LABEL_VALUES = (*FAULTS, "other")

TOOLS = ("list_files", "read_file", "write_file", "finish_stage")
TOOL_LABEL_VALUES = (*TOOLS, "other")
TOOL_OUTCOMES = ("success", "error", "rejected", "duplicate")
TOOL_OUTCOME_LABEL_VALUES = (*TOOL_OUTCOMES, "other")


def _family(
    short_name: str,
    kind: str,
    labels: tuple[str, ...],
    description: str,
    unit: str = "",
) -> MetricFamilySpec:
    return MetricFamilySpec(
        name=f"{PREFIX}{short_name}",
        kind=kind,
        labels=labels,
        description=description,
        unit=unit,
    )


STAGE_RUNS_TOTAL = "stage_runs_total"
STAGE_DURATION_SECONDS = "stage_duration_seconds"
MODEL_CALLS_TOTAL = "model_calls_total"
MODEL_CALL_DURATION_SECONDS = "model_call_duration_seconds"
MODEL_TOKENS_TOTAL = "model_tokens_total"
MODEL_SCHEMA_RETRIES_TOTAL = "model_schema_retries_total"
MODEL_ERRORS_TOTAL = "model_errors_total"
CHECKPOINTS_TOTAL = "checkpoints_total"
CHECKPOINT_RESUMES_TOTAL = "checkpoint_resumes_total"
CONTEXT_TOKENS = "context_tokens"
CONTEXT_COMPACTIONS_TOTAL = "context_compactions_total"
CONTEXT_SELECTION_EVENTS_TOTAL = "context_selection_events_total"
CONTEXT_BUDGET_UTILIZATION = "context_budget_utilization"
LIMIT_HITS_TOTAL = "limit_hits_total"
HUMAN_GATE_PAUSE_DURATION_SECONDS = "human_gate_pause_duration_seconds"
HUMAN_GATE_DECISIONS_TOTAL = "human_gate_decisions_total"
TOOL_CALLS_TOTAL = "tool_calls_total"
TOOL_CALL_DURATION_SECONDS = "tool_call_duration_seconds"
DUPLICATE_SUPPRESSIONS_TOTAL = "duplicate_suppressions_total"
PENDING_RECONCILIATIONS_TOTAL = "pending_reconciliations_total"
REPAIR_ATTEMPTS_TOTAL = "repair_attempts_total"
FAULT_INJECTIONS_TOTAL = "fault_injections_total"
RUN_DURATION_SECONDS = "run_duration_seconds"
RUNS_TOTAL = "runs_total"

METRIC_FAMILIES: dict[str, MetricFamilySpec] = {
    spec.name: spec
    for spec in (
        _family(STAGE_RUNS_TOTAL, "counter", ("stage", "outcome"), "Stage runs by outcome."),
        _family(
            STAGE_DURATION_SECONDS,
            "histogram",
            ("stage",),
            "Stage duration in seconds.",
            unit="seconds",
        ),
        _family(
            MODEL_CALLS_TOTAL,
            "counter",
            ("stage", "adapter", "outcome"),
            "Model calls by stage, adapter and outcome.",
        ),
        _family(
            MODEL_CALL_DURATION_SECONDS,
            "histogram",
            ("stage", "adapter"),
            "Model call duration in seconds.",
            unit="seconds",
        ),
        _family(
            MODEL_TOKENS_TOTAL,
            "counter",
            ("stage", "direction"),
            "Model tokens by direction (input/output).",
        ),
        _family(
            MODEL_SCHEMA_RETRIES_TOTAL,
            "counter",
            ("stage",),
            "Model schema-validation retries per stage.",
        ),
        _family(
            MODEL_ERRORS_TOTAL,
            "counter",
            ("stage", "status"),
            "Model errors by bounded status.",
        ),
        _family(CHECKPOINTS_TOTAL, "counter", ("stage",), "Committed checkpoints per stage."),
        _family(
            CHECKPOINT_RESUMES_TOTAL,
            "counter",
            ("stage",),
            "Checkpoint resumes per stage.",
        ),
        _family(
            CONTEXT_TOKENS,
            "gauge",
            ("stage", "kind"),
            "Context token budget selected/available per stage.",
        ),
        _family(
            CONTEXT_COMPACTIONS_TOTAL,
            "counter",
            ("stage",),
            "Context compactions per stage.",
        ),
        _family(
            CONTEXT_SELECTION_EVENTS_TOTAL,
            "counter",
            ("stage",),
            "Context selection events per stage.",
        ),
        _family(
            CONTEXT_BUDGET_UTILIZATION,
            "gauge",
            ("stage",),
            "Context budget utilization ratio (selected/available) per stage.",
        ),
        _family(
            LIMIT_HITS_TOTAL,
            "counter",
            ("limit",),
            "Limit hits by bounded limit name.",
        ),
        _family(
            HUMAN_GATE_PAUSE_DURATION_SECONDS,
            "gauge",
            (),
            "Current or last human gate pause duration in seconds.",
            unit="seconds",
        ),
        _family(
            HUMAN_GATE_DECISIONS_TOTAL,
            "counter",
            ("decision",),
            "Human gate approval or rejection decisions by bounded decision.",
        ),
        _family(
            TOOL_CALLS_TOTAL,
            "counter",
            ("stage", "tool", "outcome"),
            "Tool calls by stage, tool and bounded outcome.",
        ),
        _family(
            TOOL_CALL_DURATION_SECONDS,
            "histogram",
            ("stage", "tool"),
            "Tool call duration in seconds.",
            unit="seconds",
        ),
        _family(
            DUPLICATE_SUPPRESSIONS_TOTAL,
            "counter",
            ("stage", "tool"),
            "Duplicate tool calls suppressed by stage and tool.",
        ),
        _family(
            PENDING_RECONCILIATIONS_TOTAL,
            "counter",
            ("stage", "tool"),
            "Pending tool-call reconciliations by stage and tool.",
        ),
        _family(
            REPAIR_ATTEMPTS_TOTAL,
            "counter",
            ("stage",),
            "Repair attempts per stage.",
        ),
        _family(
            FAULT_INJECTIONS_TOTAL,
            "counter",
            ("stage", "fault"),
            "Injected deterministic faults by stage and bounded fault kind.",
        ),
        _family(
            RUN_DURATION_SECONDS,
            "histogram",
            ("mode",),
            "Run duration in seconds at terminal state.",
            unit="seconds",
        ),
        _family(
            RUNS_TOTAL,
            "counter",
            ("mode", "outcome"),
            "Runs by mode and terminal outcome.",
        ),
    )
}

REQUIRED_BASELINE_FAMILIES: tuple[str, ...] = (
    f"{PREFIX}{STAGE_RUNS_TOTAL}",
    f"{PREFIX}{STAGE_DURATION_SECONDS}",
    f"{PREFIX}{MODEL_CALLS_TOTAL}",
    f"{PREFIX}{MODEL_CALL_DURATION_SECONDS}",
    f"{PREFIX}{MODEL_TOKENS_TOTAL}",
    f"{PREFIX}{MODEL_SCHEMA_RETRIES_TOTAL}",
    f"{PREFIX}{MODEL_ERRORS_TOTAL}",
    f"{PREFIX}{CHECKPOINTS_TOTAL}",
    f"{PREFIX}{CHECKPOINT_RESUMES_TOTAL}",
    f"{PREFIX}{CONTEXT_TOKENS}",
    f"{PREFIX}{CONTEXT_COMPACTIONS_TOTAL}",
    f"{PREFIX}{CONTEXT_SELECTION_EVENTS_TOTAL}",
    f"{PREFIX}{CONTEXT_BUDGET_UTILIZATION}",
    f"{PREFIX}{LIMIT_HITS_TOTAL}",
    f"{PREFIX}{HUMAN_GATE_PAUSE_DURATION_SECONDS}",
    f"{PREFIX}{HUMAN_GATE_DECISIONS_TOTAL}",
    f"{PREFIX}{RUN_DURATION_SECONDS}",
    f"{PREFIX}{RUNS_TOTAL}",
)

_STAGE_MODEL_FAMILIES: tuple[str, ...] = (
    f"{PREFIX}{STAGE_RUNS_TOTAL}",
    f"{PREFIX}{STAGE_DURATION_SECONDS}",
    f"{PREFIX}{MODEL_CALLS_TOTAL}",
    f"{PREFIX}{MODEL_CALL_DURATION_SECONDS}",
    f"{PREFIX}{MODEL_TOKENS_TOTAL}",
    f"{PREFIX}{MODEL_SCHEMA_RETRIES_TOTAL}",
    f"{PREFIX}{MODEL_ERRORS_TOTAL}",
    f"{PREFIX}{CHECKPOINTS_TOTAL}",
    f"{PREFIX}{CHECKPOINT_RESUMES_TOTAL}",
    f"{PREFIX}{CONTEXT_TOKENS}",
    f"{PREFIX}{CONTEXT_COMPACTIONS_TOTAL}",
    f"{PREFIX}{CONTEXT_SELECTION_EVENTS_TOTAL}",
    f"{PREFIX}{CONTEXT_BUDGET_UTILIZATION}",
    f"{PREFIX}{LIMIT_HITS_TOTAL}",
    f"{PREFIX}{HUMAN_GATE_PAUSE_DURATION_SECONDS}",
    f"{PREFIX}{HUMAN_GATE_DECISIONS_TOTAL}",
    f"{PREFIX}{RUN_DURATION_SECONDS}",
    f"{PREFIX}{RUNS_TOTAL}",
)

_STAGE_TOOL_FAMILIES: tuple[str, ...] = (
    f"{PREFIX}{TOOL_CALLS_TOTAL}",
    f"{PREFIX}{TOOL_CALL_DURATION_SECONDS}",
    f"{PREFIX}{DUPLICATE_SUPPRESSIONS_TOTAL}",
    f"{PREFIX}{PENDING_RECONCILIATIONS_TOTAL}",
)

_STAGE_FAULT_FAMILIES: tuple[str, ...] = (f"{PREFIX}{FAULT_INJECTIONS_TOTAL}",)

STAGE_APPLICABLE_FAMILIES: dict[str, tuple[str, ...]] = {
    "spec_gate": _STAGE_MODEL_FAMILIES,
    "planner": _STAGE_MODEL_FAMILIES,
    "human_gate": (
        f"{PREFIX}{STAGE_RUNS_TOTAL}",
        f"{PREFIX}{STAGE_DURATION_SECONDS}",
        f"{PREFIX}{CHECKPOINTS_TOTAL}",
        f"{PREFIX}{CHECKPOINT_RESUMES_TOTAL}",
        f"{PREFIX}{HUMAN_GATE_PAUSE_DURATION_SECONDS}",
        f"{PREFIX}{HUMAN_GATE_DECISIONS_TOTAL}",
        f"{PREFIX}{RUN_DURATION_SECONDS}",
        f"{PREFIX}{RUNS_TOTAL}",
    ),
    "builder": (*_STAGE_MODEL_FAMILIES, *_STAGE_TOOL_FAMILIES, *_STAGE_FAULT_FAMILIES),
    "verifier_repair": (
        *_STAGE_MODEL_FAMILIES,
        *_STAGE_TOOL_FAMILIES,
        f"{PREFIX}{REPAIR_ATTEMPTS_TOTAL}",
        *_STAGE_FAULT_FAMILIES,
    ),
    "release_verify": (
        f"{PREFIX}{STAGE_RUNS_TOTAL}",
        f"{PREFIX}{STAGE_DURATION_SECONDS}",
        f"{PREFIX}{CHECKPOINTS_TOTAL}",
        f"{PREFIX}{CHECKPOINT_RESUMES_TOTAL}",
        f"{PREFIX}{LIMIT_HITS_TOTAL}",
        f"{PREFIX}{RUN_DURATION_SECONDS}",
        f"{PREFIX}{RUNS_TOTAL}",
    ),
    "dod_report": (
        f"{PREFIX}{STAGE_RUNS_TOTAL}",
        f"{PREFIX}{STAGE_DURATION_SECONDS}",
        f"{PREFIX}{CHECKPOINTS_TOTAL}",
        f"{PREFIX}{CHECKPOINT_RESUMES_TOTAL}",
        f"{PREFIX}{LIMIT_HITS_TOTAL}",
        f"{PREFIX}{RUN_DURATION_SECONDS}",
        f"{PREFIX}{RUNS_TOTAL}",
    ),
}


def applicable_families(stage: str) -> tuple[str, ...]:
    """Returns the baseline required metric families applicable to a stage."""
    return STAGE_APPLICABLE_FAMILIES.get(stage, ())
