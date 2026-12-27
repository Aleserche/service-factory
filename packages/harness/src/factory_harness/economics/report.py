"""Per-run economic report rendering and atomic file writing."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from factory_harness.economics.aggregation import build_run_economics
from factory_harness.economics.pricing import PricingCatalog
from factory_harness.redaction import Redactor


def _value_text(value: Any) -> str:
    if isinstance(value, Mapping) and "status" in value:
        raw = value.get("value")
        status = value.get("status")
        if raw is None:
            return f"unavailable ({value.get('reason') or status})"
        if isinstance(raw, float):
            return f"{raw:.6g} [{status}]"
        return f"{raw} [{status}]"
    if value is None:
        return "unavailable"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_economics_markdown(document: Mapping[str, Any]) -> str:
    """Renders a compact human-readable summary from an economics document."""

    run_id = str(document.get("run_id") or "unknown")
    lines: list[str] = [f"# Economic report — `{run_id}`", ""]
    lines.extend(
        [
            "## Outcome",
            "",
            f"- Status: `{document.get('status', 'unknown')}`",
            f"- Mode: `{document.get('mode', 'unknown')}`",
        ]
    )
    outcome = document.get("outcome") if isinstance(document.get("outcome"), Mapping) else {}
    lines.append(f"- Success: `{outcome.get('success', False)}`")
    if outcome.get("failure_stage") is not None:
        lines.append(f"- Failure stage: `{outcome.get('failure_stage')}`")
    if outcome.get("failure_classification") is not None:
        lines.append(f"- Failure classification: `{outcome.get('failure_classification')}`")
    lines.append(f"- Repair attempts: `{outcome.get('repair_attempts', 0)}`")
    lines.append(f"- Schema retries: `{outcome.get('schema_retries', 0)}`")
    manual = (
        outcome.get("manual_interventions")
        if isinstance(outcome.get("manual_interventions"), Mapping)
        else {}
    )
    lines.append(
        f"- Manual interventions: `{manual.get('total', 0)}` "
        f"(decisions `{manual.get('human_decisions', 0)}`, "
        f"resumes `{manual.get('resumes', 0)}`)"
    )
    lines.append(f"- Wall clock: {_value_text(document.get('wall_clock'))}")
    acceptance = (
        document.get("acceptance")
        if isinstance(document.get("acceptance"), Mapping)
        else {"status": "unavailable"}
    )
    lines.append(f"- Independent acceptance: `{acceptance.get('status', 'unavailable')}`")
    if acceptance.get("reason"):
        lines.append(f"  - Reason: `{acceptance.get('reason')}`")
    lines.append("")

    totals = document.get("totals") if isinstance(document.get("totals"), Mapping) else {}
    lines.extend(["## Totals", ""])
    lines.append(f"- Logical calls: `{totals.get('logical_calls', 0)}`")
    lines.append(f"- Physical API requests: `{totals.get('api_requests', 0)}`")
    usage = totals.get("usage") if isinstance(totals.get("usage"), Mapping) else {}
    if usage:
        lines.append("")
        lines.append("| Token kind | Value |")
        lines.append("| --- | --- |")
        for key in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "cache_write_tokens",
            "reasoning_tokens",
            "total_tokens",
        ):
            lines.append(f"| {key} | {_md_escape(_value_text(usage.get(key)))} |")
    cost = document.get("cost") if isinstance(document.get("cost"), Mapping) else {}
    if cost:
        lines.append("")
        lines.append(f"- Accounted cost: {_value_text(cost.get('accounted'))}")
        lines.append(f"- Provider-reported cost: {_value_text(cost.get('provider_reported'))}")
        lines.append(f"- Estimated cost: {_value_text(cost.get('estimated'))}")
        if cost.get("pricing_versions"):
            lines.append(
                "- Pricing version(s): "
                + ", ".join(f"`{item}`" for item in cost.get("pricing_versions") or [])
            )
    lines.append("")

    stages = document.get("stages") if isinstance(document.get("stages"), Mapping) else {}
    if stages:
        lines.extend(
            [
                "## Stages",
                "",
                "| Stage | Calls | API req | Wall s | Model s | Tool s | Gate s "
                "| Overlap s | Input | Output | Cost |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |",
            ]
        )
        for stage, bundle in stages.items():
            if not isinstance(bundle, Mapping):
                continue
            stage_usage = bundle.get("usage") if isinstance(bundle.get("usage"), Mapping) else {}
            stage_cost = bundle.get("cost") if isinstance(bundle.get("cost"), Mapping) else {}
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_escape(str(stage)),
                        str(bundle.get("logical_calls", 0)),
                        str(bundle.get("api_requests", 0)),
                        _md_escape(_value_text(bundle.get("wall_clock"))),
                        _md_escape(_value_text(bundle.get("model_api_duration"))),
                        _md_escape(_value_text(bundle.get("tool_duration"))),
                        _md_escape(_value_text(bundle.get("gate_duration"))),
                        _md_escape(_value_text(bundle.get("parallel_overlap"))),
                        _md_escape(_value_text(stage_usage.get("input_tokens"))),
                        _md_escape(_value_text(stage_usage.get("output_tokens"))),
                        _md_escape(_value_text(stage_cost.get("accounted"))),
                    ]
                )
                + " |"
            )
        lines.append("")

    context = document.get("context") if isinstance(document.get("context"), Mapping) else {}
    if context:
        lines.extend(["## Context", ""])
        for key in (
            "estimated_request_tokens",
            "system_instruction_tokens",
            "tool_definition_tokens",
            "conversation_history_tokens",
            "tool_result_tokens",
            "selected_context_tokens",
            "unique_introduced_tokens",
            "introduced_tokens",
            "repeated_tokens",
            "compaction_saved_tokens",
            "cache_hit_ratio",
            "input_output_ratio",
            "caf",
            "caf_proxy",
        ):
            if key in context:
                lines.append(f"- {key}: {_value_text(context.get(key))}")
        lines.append("")

    warnings = []
    measurement = document.get("measurement")
    if isinstance(measurement, Mapping):
        raw_warnings = measurement.get("warnings")
        if isinstance(raw_warnings, list):
            warnings = [str(item) for item in raw_warnings]
    if warnings:
        lines.extend(["## Warnings", ""])
        lines.extend(f"- `{item}`" for item in warnings)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def write_economics_files(
    run_dir: str | Path,
    store: Any,
    run_id: str,
    *,
    pricing: PricingCatalog | None = None,
    acceptance: Mapping[str, Mapping[str, Any]] | None = None,
    legacy_overrides: Mapping[str, Any] | None = None,
    redactor: Redactor | None = None,
) -> tuple[Path, Path]:
    """Writes redacted economics.json and economics.md atomically under run_dir."""
    redact = redactor or Redactor()
    document = build_run_economics(
        store,
        run_id,
        pricing=pricing,
        acceptance=acceptance,
        legacy_overrides=legacy_overrides,
    )
    redacted_document = redact.redact_value(document)
    run_path = Path(run_dir)
    json_path = run_path / "economics.json"
    md_path = run_path / "economics.md"
    _write_text_atomic(
        json_path,
        json.dumps(redacted_document, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
    )
    markdown = redact.redact_text(render_economics_markdown(redacted_document))
    _write_text_atomic(md_path, markdown)
    return json_path, md_path


__all__ = ["render_economics_markdown", "write_economics_files"]
