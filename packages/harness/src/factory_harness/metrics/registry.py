"""In-process Prometheus registry and recorder for harness self-metrics."""

from __future__ import annotations

from typing import Any

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    generate_latest,
)

from factory_harness.metrics import catalog

# Keep the exported snapshot to the canonical catalog families (no *_created series).
disable_created_metrics()


def _normalize(value: str, allowed: tuple[str, ...]) -> str:
    return value if value in allowed else "other"


class HarnessMetrics:
    """One registry per run; labels are strictly bounded."""

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry or CollectorRegistry()

        self.stage_runs_total = Counter(
            f"{catalog.PREFIX}{catalog.STAGE_RUNS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.STAGE_RUNS_TOTAL}"].description,
            ("stage", "outcome"),
            registry=self.registry,
        )
        self.stage_duration_seconds = Histogram(
            f"{catalog.PREFIX}{catalog.STAGE_DURATION_SECONDS}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.STAGE_DURATION_SECONDS}"
            ].description,
            ("stage",),
            registry=self.registry,
        )
        self.model_calls_total = Counter(
            f"{catalog.PREFIX}{catalog.MODEL_CALLS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.MODEL_CALLS_TOTAL}"].description,
            ("stage", "adapter", "outcome"),
            registry=self.registry,
        )
        self.model_call_duration_seconds = Histogram(
            f"{catalog.PREFIX}{catalog.MODEL_CALL_DURATION_SECONDS}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.MODEL_CALL_DURATION_SECONDS}"
            ].description,
            ("stage", "adapter"),
            registry=self.registry,
        )
        self.model_tokens_total = Counter(
            f"{catalog.PREFIX}{catalog.MODEL_TOKENS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.MODEL_TOKENS_TOTAL}"].description,
            ("stage", "direction"),
            registry=self.registry,
        )
        self.model_schema_retries_total = Counter(
            f"{catalog.PREFIX}{catalog.MODEL_SCHEMA_RETRIES_TOTAL}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.MODEL_SCHEMA_RETRIES_TOTAL}"
            ].description,
            ("stage",),
            registry=self.registry,
        )
        self.model_errors_total = Counter(
            f"{catalog.PREFIX}{catalog.MODEL_ERRORS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.MODEL_ERRORS_TOTAL}"].description,
            ("stage", "status"),
            registry=self.registry,
        )
        self.checkpoints_total = Counter(
            f"{catalog.PREFIX}{catalog.CHECKPOINTS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.CHECKPOINTS_TOTAL}"].description,
            ("stage",),
            registry=self.registry,
        )
        self.checkpoint_resumes_total = Counter(
            f"{catalog.PREFIX}{catalog.CHECKPOINT_RESUMES_TOTAL}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.CHECKPOINT_RESUMES_TOTAL}"
            ].description,
            ("stage",),
            registry=self.registry,
        )
        self.context_tokens = Gauge(
            f"{catalog.PREFIX}{catalog.CONTEXT_TOKENS}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.CONTEXT_TOKENS}"].description,
            ("stage", "kind"),
            registry=self.registry,
        )
        self.context_compactions_total = Counter(
            f"{catalog.PREFIX}{catalog.CONTEXT_COMPACTIONS_TOTAL}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.CONTEXT_COMPACTIONS_TOTAL}"
            ].description,
            ("stage",),
            registry=self.registry,
        )
        self.context_selection_events_total = Counter(
            f"{catalog.PREFIX}{catalog.CONTEXT_SELECTION_EVENTS_TOTAL}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.CONTEXT_SELECTION_EVENTS_TOTAL}"
            ].description,
            ("stage",),
            registry=self.registry,
        )
        self.context_budget_utilization = Gauge(
            f"{catalog.PREFIX}{catalog.CONTEXT_BUDGET_UTILIZATION}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.CONTEXT_BUDGET_UTILIZATION}"
            ].description,
            ("stage",),
            registry=self.registry,
        )
        self.limit_hits_total = Counter(
            f"{catalog.PREFIX}{catalog.LIMIT_HITS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.LIMIT_HITS_TOTAL}"].description,
            ("limit",),
            registry=self.registry,
        )
        self.human_gate_pause_duration_seconds = Gauge(
            f"{catalog.PREFIX}{catalog.HUMAN_GATE_PAUSE_DURATION_SECONDS}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.HUMAN_GATE_PAUSE_DURATION_SECONDS}"
            ].description,
            registry=self.registry,
        )
        self.human_gate_decisions_total = Counter(
            f"{catalog.PREFIX}{catalog.HUMAN_GATE_DECISIONS_TOTAL}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.HUMAN_GATE_DECISIONS_TOTAL}"
            ].description,
            ("decision",),
            registry=self.registry,
        )
        self.tool_calls_total = Counter(
            f"{catalog.PREFIX}{catalog.TOOL_CALLS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.TOOL_CALLS_TOTAL}"].description,
            ("stage", "tool", "outcome"),
            registry=self.registry,
        )
        self.tool_call_duration_seconds = Histogram(
            f"{catalog.PREFIX}{catalog.TOOL_CALL_DURATION_SECONDS}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.TOOL_CALL_DURATION_SECONDS}"
            ].description,
            ("stage", "tool"),
            registry=self.registry,
        )
        self.duplicate_suppressions_total = Counter(
            f"{catalog.PREFIX}{catalog.DUPLICATE_SUPPRESSIONS_TOTAL}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.DUPLICATE_SUPPRESSIONS_TOTAL}"
            ].description,
            ("stage", "tool"),
            registry=self.registry,
        )
        self.pending_reconciliations_total = Counter(
            f"{catalog.PREFIX}{catalog.PENDING_RECONCILIATIONS_TOTAL}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.PENDING_RECONCILIATIONS_TOTAL}"
            ].description,
            ("stage", "tool"),
            registry=self.registry,
        )
        self.repair_attempts_total = Counter(
            f"{catalog.PREFIX}{catalog.REPAIR_ATTEMPTS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.REPAIR_ATTEMPTS_TOTAL}"].description,
            ("stage",),
            registry=self.registry,
        )
        self.fault_injections_total = Counter(
            f"{catalog.PREFIX}{catalog.FAULT_INJECTIONS_TOTAL}",
            catalog.METRIC_FAMILIES[
                f"{catalog.PREFIX}{catalog.FAULT_INJECTIONS_TOTAL}"
            ].description,
            ("stage", "fault"),
            registry=self.registry,
        )
        self.run_duration_seconds = Histogram(
            f"{catalog.PREFIX}{catalog.RUN_DURATION_SECONDS}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.RUN_DURATION_SECONDS}"].description,
            ("mode",),
            registry=self.registry,
        )
        self.runs_total = Counter(
            f"{catalog.PREFIX}{catalog.RUNS_TOTAL}",
            catalog.METRIC_FAMILIES[f"{catalog.PREFIX}{catalog.RUNS_TOTAL}"].description,
            ("mode", "outcome"),
            registry=self.registry,
        )

        # Bounded families emit zero-valued samples so coverage presence is checkable.
        for limit_name in catalog.LIMIT_LABEL_VALUES:
            self.limit_hits_total.labels(limit=limit_name).inc(0)
        for decision in catalog.DECISIONS:
            self.human_gate_decisions_total.labels(decision=decision).inc(0)

    def ensure_stage(self, stage: str, model_stage: bool = True) -> str:
        """Creates zero-valued samples for bounded stage families; returns label value."""
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        self.checkpoints_total.labels(stage=stage_label).inc(0)
        self.checkpoint_resumes_total.labels(stage=stage_label).inc(0)
        if stage == "human_gate":
            self.human_gate_pause_duration_seconds.set(0)
        if model_stage:
            self.model_schema_retries_total.labels(stage=stage_label).inc(0)
            for code in catalog.MODEL_ERROR_STATUS_LABEL_VALUES:
                self.model_errors_total.labels(stage=stage_label, status=code).inc(0)
            for kind in catalog.CONTEXT_KIND_LABEL_VALUES:
                self.context_tokens.labels(stage=stage_label, kind=kind).set(0)
            self.context_compactions_total.labels(stage=stage_label).inc(0)
            self.context_selection_events_total.labels(stage=stage_label).inc(0)
            self.context_budget_utilization.labels(stage=stage_label).set(0)
            if stage in {"builder", "verifier_repair"}:
                for tool in catalog.TOOL_LABEL_VALUES:
                    for outcome in catalog.TOOL_OUTCOME_LABEL_VALUES:
                        self.tool_calls_total.labels(
                            stage=stage_label, tool=tool, outcome=outcome
                        ).inc(0)
                    _ = self.tool_call_duration_seconds.labels(stage=stage_label, tool=tool)
                    self.duplicate_suppressions_total.labels(stage=stage_label, tool=tool).inc(0)
                    self.pending_reconciliations_total.labels(stage=stage_label, tool=tool).inc(0)
                for fault in catalog.FAULT_LABEL_VALUES:
                    self.fault_injections_total.labels(stage=stage_label, fault=fault).inc(0)
                if stage == "verifier_repair":
                    self.repair_attempts_total.labels(stage=stage_label).inc(0)
        return stage_label

    def ensure_model_families(self, stage: str, adapter: str) -> None:
        """Creates zero-valued samples for model families for a stage/adapter."""
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        adapter_label = _normalize(adapter, catalog.ADAPTER_LABEL_VALUES)
        for outcome in catalog.MODEL_CALL_OUTCOME_LABEL_VALUES:
            self.model_calls_total.labels(
                stage=stage_label, adapter=adapter_label, outcome=outcome
            ).inc(0)
        _ = self.model_call_duration_seconds.labels(stage=stage_label, adapter=adapter_label)
        for direction in catalog.TOKEN_DIRECTIONS:
            self.model_tokens_total.labels(stage=stage_label, direction=direction).inc(0)
        self.model_schema_retries_total.labels(stage=stage_label).inc(0)
        for code in catalog.MODEL_ERROR_STATUS_LABEL_VALUES:
            self.model_errors_total.labels(stage=stage_label, status=code).inc(0)
        for kind in catalog.CONTEXT_KINDS:
            self.context_tokens.labels(stage=stage_label, kind=kind).set(0)
        self.context_compactions_total.labels(stage=stage_label).inc(0)
        self.context_selection_events_total.labels(stage=stage_label).inc(0)
        self.context_budget_utilization.labels(stage=stage_label).set(0)

    def record_stage_started(self, stage: str, *, model_stage: bool = True) -> None:
        self.ensure_stage(stage, model_stage=model_stage)

    def record_stage_run(self, stage: str, outcome: str, duration_s: float) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        outcome_label = _normalize(outcome, catalog.FLOW_OUTCOME_LABEL_VALUES)
        self.stage_runs_total.labels(stage=stage_label, outcome=outcome_label).inc()
        self.stage_duration_seconds.labels(stage=stage_label).observe(max(0.0, duration_s))

    def record_model_call(
        self,
        stage: str,
        adapter: str,
        outcome: str,
        duration_s: float,
        tokens_in: int | None = 0,
        tokens_out: int | None = 0,
    ) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        adapter_label = _normalize(adapter, catalog.ADAPTER_LABEL_VALUES)
        outcome_label = _normalize(outcome, catalog.MODEL_CALL_OUTCOME_LABEL_VALUES)
        self.model_calls_total.labels(
            stage=stage_label, adapter=adapter_label, outcome=outcome_label
        ).inc()
        self.model_call_duration_seconds.labels(stage=stage_label, adapter=adapter_label).observe(
            max(0.0, duration_s)
        )
        if tokens_in is not None:
            self.model_tokens_total.labels(stage=stage_label, direction="input").inc(
                max(0, tokens_in)
            )
        if tokens_out is not None:
            self.model_tokens_total.labels(stage=stage_label, direction="output").inc(
                max(0, tokens_out)
            )

    def record_model_schema_retry(self, stage: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        self.model_schema_retries_total.labels(stage=stage_label).inc()

    def record_model_error(self, stage: str, code: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        status_label = _normalize(code, catalog.MODEL_ERROR_STATUS_LABEL_VALUES)
        self.model_errors_total.labels(stage=stage_label, status=status_label).inc()

    def record_checkpoint(self, stage: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        self.checkpoints_total.labels(stage=stage_label).inc()

    def record_checkpoint_resume(self, stage: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        self.checkpoint_resumes_total.labels(stage=stage_label).inc()

    def set_context_tokens(
        self,
        stage: str,
        *,
        selected: int | None = None,
        available: int | None = None,
    ) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        if selected is not None:
            self.context_tokens.labels(stage=stage_label, kind="selected").set(max(0, selected))
        if available is not None:
            self.context_tokens.labels(stage=stage_label, kind="available").set(max(0, available))

    def record_context_compaction(self, stage: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        self.context_compactions_total.labels(stage=stage_label).inc()

    def record_context_selection(
        self,
        stage: str,
        *,
        selected: int | None = None,
        available: int | None = None,
    ) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        self.set_context_tokens(stage, selected=selected, available=available)
        self.context_selection_events_total.labels(stage=stage_label).inc()
        if selected is not None and available is not None and available > 0:
            ratio = max(0.0, min(1.0, float(selected) / float(available)))
        else:
            ratio = 0.0
        self.context_budget_utilization.labels(stage=stage_label).set(ratio)

    def record_limit_hit(self, limit: str) -> None:
        limit_label = _normalize(limit, catalog.LIMIT_LABEL_VALUES)
        self.limit_hits_total.labels(limit=limit_label).inc()

    def set_human_gate_pause_duration(self, seconds: float) -> None:
        self.human_gate_pause_duration_seconds.set(max(0.0, float(seconds)))

    def record_human_gate_decision(self, decision: str) -> None:
        decision_label = _normalize(decision, catalog.DECISION_LABEL_VALUES)
        self.human_gate_decisions_total.labels(decision=decision_label).inc()

    def record_tool_call(self, stage: str, tool: str, outcome: str, duration_s: float) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        tool_label = _normalize(tool, catalog.TOOL_LABEL_VALUES)
        outcome_label = _normalize(outcome, catalog.TOOL_OUTCOME_LABEL_VALUES)
        self.tool_calls_total.labels(
            stage=stage_label, tool=tool_label, outcome=outcome_label
        ).inc()
        self.tool_call_duration_seconds.labels(stage=stage_label, tool=tool_label).observe(
            max(0.0, duration_s)
        )

    def record_duplicate_suppression(self, stage: str, tool: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        tool_label = _normalize(tool, catalog.TOOL_LABEL_VALUES)
        self.duplicate_suppressions_total.labels(stage=stage_label, tool=tool_label).inc()

    def record_pending_reconciliation(self, stage: str, tool: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        tool_label = _normalize(tool, catalog.TOOL_LABEL_VALUES)
        self.pending_reconciliations_total.labels(stage=stage_label, tool=tool_label).inc()

    def record_repair_attempt(self, stage: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        self.repair_attempts_total.labels(stage=stage_label).inc()

    def record_fault_injection(self, stage: str, fault: str) -> None:
        stage_label = _normalize(stage, catalog.STAGE_LABEL_VALUES)
        fault_label = _normalize(fault, catalog.FAULT_LABEL_VALUES)
        self.fault_injections_total.labels(stage=stage_label, fault=fault_label).inc()

    def record_run(self, mode: str, outcome: str, duration_s: float) -> None:
        mode_label = _normalize(mode, catalog.MODE_LABEL_VALUES)
        outcome_label = _normalize(outcome, catalog.RUN_OUTCOME_LABEL_VALUES)
        self.runs_total.labels(mode=mode_label, outcome=outcome_label).inc()
        self.run_duration_seconds.labels(mode=mode_label).observe(max(0.0, duration_s))

    def render_prometheus(self) -> str:
        return generate_latest(self.registry).decode("utf-8")

    def snapshot_summary(self) -> dict[str, Any]:
        """Returns a JSON-serializable summary of all metric families and samples."""
        families: dict[str, Any] = {}
        for metric in self.registry.collect():
            samples: list[dict[str, Any]] = [
                {
                    "name": sample.name,
                    "labels": {str(key): str(value) for key, value in sample.labels.items()},
                    "value": float(sample.value),
                }
                for sample in metric.samples
            ]
            samples.sort(key=lambda item: (item["name"], sorted(item["labels"].items())))
            family_name = metric.name
            if metric.type == "counter" and not family_name.endswith("_total"):
                family_name = f"{family_name}_total"
            families[family_name] = {"type": metric.type, "samples": samples}
        return {name: families[name] for name in sorted(families)}
