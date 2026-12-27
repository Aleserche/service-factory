from __future__ import annotations

import json
from pathlib import Path

import pytest
from factory_harness.economics.aggregation import (
    build_run_economics,
    load_acceptance_file,
)
from factory_harness.economics.context_analysis import analyze_request_context
from factory_harness.economics.pricing import PricingCatalog, PricingEntry
from factory_harness.economics.report import render_economics_markdown, write_economics_files
from factory_harness.model import ModelMessage, ModelRequest
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.trace import record_trace_event

RUN_ID = "20261227T120000Z-econ-a1b2c3"
STAGES = (
    "spec_gate",
    "planner",
    "human_gate",
    "builder",
    "verifier_repair",
    "release_verify",
    "dod_report",
)


def _store(tmp_path: Path, *, status: str = "completed", error_code: str | None = None) -> RunStore:
    store = RunStore(tmp_path / RUN_ID / "state.sqlite3")
    store.create_run(RUN_ID, "demo", "live", "0.1.0", status=status)
    if status != "running":
        store.update_run(RUN_ID, status=status, error_code=error_code)
    return store


def _gates(store: RunStore, statuses: dict[str, str]) -> None:
    for gate_id in ("G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"):
        status = statuses.get(gate_id, "pass")
        store.record_gate_evidence(
            RUN_ID,
            gate_id=gate_id,
            name=gate_id.lower(),
            status=status,
            required=True,
            started_at="2026-12-27T12:00:00Z",
            finished_at="2026-12-27T12:00:01Z",
            command="gate",
            exit_code=0 if status == "pass" else 1,
            facts={"status": status},
            artifacts=[],
        )


def _logical_call(store: RunStore, stage: str, index: int) -> int:
    call_id, _ = store.start_model_call(
        RUN_ID, stage, "default", f"sha256:{index:064x}", "opencode", attempt=1
    )
    store.complete_model_call(call_id, {"structured": {"ok": True}}, 1, 1, "stop", 10)
    return call_id


def _request(
    store: RunStore,
    call_id: int,
    *,
    stage: str,
    index: int,
    provider: str = "opencode",
    model_id: str = "model-a",
    input_tokens: int | None = 100,
    output_tokens: int | None = 20,
    cached_input_tokens: int | None = None,
    cache_write_tokens: int | None = None,
    reasoning_tokens: int | None = None,
    total_tokens: int | None = 120,
    total_tokens_source: str = "derived",
    duration_ms: int | None = 1000,
    reason: str = "initial",
    fallback_index: int = 0,
    repair_cycle: int | None = None,
    outcome: str = "success",
    fail: bool = False,
    usage_source: str = "provider_reported",
    billing_status: str = "measured",
) -> int:
    request_id = store.start_model_api_request(
        RUN_ID,
        logical_call_id=call_id,
        stage=stage,
        model_call_index=index,
        attempt=1,
        scenario="default",
        request_digest=f"sha256:{index:064x}",
        provider=provider,
        adapter="opencode",
        model_id=model_id,
        reason=reason,
        fallback_index=fallback_index,
        repair_cycle=repair_cycle,
    )
    if fail:
        store.fail_model_api_request(
            request_id,
            outcome="unavailable",
            error_code="model_unavailable",
            duration_ms=duration_ms,
            billing_status="unknown",
        )
        return request_id
    store.complete_model_api_request(
        request_id,
        outcome=outcome,
        duration_ms=duration_ms,
        finish_reason="stop",
        error_code=None,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
        cache_write_tokens=cache_write_tokens,
        reasoning_tokens=reasoning_tokens,
        total_tokens=total_tokens,
        total_tokens_source=total_tokens_source,
        provider_reported_cost=None,
        provider_cost_currency=None,
        usage_source=usage_source,
        usage_semantics="openai_chat_completions_v1",
        billing_status=billing_status,
    )
    return request_id


def _context(
    store: RunStore,
    call_id: int,
    *,
    stage: str,
    index: int,
    text: str,
    extra_text: str = "",
) -> None:
    request = ModelRequest(
        messages=[
            ModelMessage(role="system", content=text),
            ModelMessage(role="user", content=extra_text or "selected"),
        ]
    )
    analysis = analyze_request_context(RUN_ID, request)
    store.record_model_context(
        RUN_ID,
        logical_call_id=call_id,
        stage=stage,
        model_call_index=index,
        estimated_request_tokens=analysis.estimated_request_tokens,
        component_counts=analysis.component_counts,
        units=analysis.units,
        estimator=analysis.estimator,
    )


def _preview_entry() -> PricingEntry:
    return PricingEntry(
        provider="opencode",
        model_id="model-a",
        billing_mode="payg",
        currency="USD",
        input_per_million=1.0,
        cached_input_per_million=0.5,
        output_per_million=2.0,
        source="test-rate-card",
    )


def _catalog(*entries: PricingEntry) -> PricingCatalog:
    return PricingCatalog(
        pricing_version="2026-12-27.1",
        source="test-rate-card",
        entries=list(entries or (_preview_entry(),)),
    )


def test_successful_run_report_has_stage_tokens_cost_context_and_caf(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        spec_call = _logical_call(store, "spec_gate", 1)
        builder_call = _logical_call(store, "builder", 2)
        _request(
            store,
            spec_call,
            stage="spec_gate",
            index=1,
            input_tokens=100,
            output_tokens=20,
            cached_input_tokens=40,
            reasoning_tokens=5,
            total_tokens=120,
        )
        _request(
            store,
            builder_call,
            stage="builder",
            index=2,
            input_tokens=50,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=55,
        )
        _context(
            store,
            spec_call,
            stage="spec_gate",
            index=1,
            text="s" * 40,
            extra_text="u" * 160,
        )
        _context(
            store,
            builder_call,
            stage="builder",
            index=1,
            text="s" * 40,
            extra_text="u" * 60,
        )
        store.record_context_compaction_event(
            RUN_ID, stage="spec_gate", model_call_index=1, before_tokens=80, after_tokens=50
        )
        span = store.start_operation_span(
            RUN_ID, stage="spec_gate", operation="stage", name="spec_gate"
        )
        store.finish_operation_span(span, status="pass", duration_ms=1000)
        span = store.start_operation_span(
            RUN_ID, stage="builder", operation="stage", name="builder"
        )
        store.finish_operation_span(span, status="pass", duration_ms=2000)
        record_trace_event(
            store,
            RUN_ID,
            {
                "stage": "builder",
                "attempt": 1,
                "event": "tool_result",
                "status": "ok",
                "duration_ms": 200,
                "tool": "write_file",
            },
        )

        doc = build_run_economics(
            store,
            RUN_ID,
            pricing=_catalog(),
            acceptance={RUN_ID: {"accepted": True, "quality_score": 8.0}},
        )

        assert doc["schema_version"] == "1"
        assert doc["outcome"]["success"] is True
        assert doc["outcome"]["failure_stage"] is None
        assert doc["outcome"]["failure_classification"] is None
        assert doc["measurement"]["request_source"] == "ledger"
        assert doc["acceptance"]["status"] == "accepted"

        spec = doc["stages"]["spec_gate"]
        assert spec["logical_calls"] == 1
        assert spec["api_requests"] == 1
        assert spec["usage"]["input_tokens"] == {
            "value": 100.0,
            "status": "measured",
            "reason": None,
        }
        assert spec["usage"]["cached_input_tokens"]["value"] == 40.0
        assert spec["usage"]["reasoning_tokens"]["value"] == 5.0
        assert spec["wall_clock"]["value"] == pytest.approx(1.0)
        assert spec["model_api_duration"]["value"] == pytest.approx(1.0)
        assert spec["cost"]["accounted"]["status"] == "estimated"
        assert spec["cost"]["accounted"]["value"] == pytest.approx(0.00012)
        assert spec["cost"]["pricing_versions"] == ["2026-12-27.1"]

        builder = doc["stages"]["builder"]
        assert builder["tool_duration"]["value"] == pytest.approx(0.2)
        assert builder["cost"]["accounted"]["value"] == pytest.approx(0.00006)

        totals = doc["totals"]
        assert totals["api_requests"] == 2
        assert totals["usage"]["input_tokens"]["value"] == 150.0
        assert totals["usage"]["output_tokens"]["value"] == 25.0
        assert totals["usage"]["total_tokens"]["value"] == 175.0
        assert totals["usage"]["cache_write_tokens"]["status"] == "unavailable"
        assert totals["usage"]["cache_write_tokens"]["value"] is None
        assert totals["cost"]["accounted"]["value"] == pytest.approx(0.00018)
        assert totals["wall_clock"]["value"] == pytest.approx(3.0)

        context = doc["context"]
        assert context["unique_introduced_tokens"]["value"] == pytest.approx(65.0)
        assert context["estimated_request_tokens"]["value"] == pytest.approx(75.0)
        assert context["repeated_tokens"]["value"] == pytest.approx(10.0)
        assert context["compaction_saved_tokens"]["value"] == pytest.approx(30.0)
        assert context["cache_hit_ratio"]["value"] == pytest.approx(40.0 / 150.0)
        assert context["input_output_ratio"]["value"] == pytest.approx(150.0 / 25.0)
        assert context["caf"]["value"] == pytest.approx(150.0 / 65.0)
        assert context["caf"]["status"] == "estimated"
        assert context["caf_proxy"]["value"] == pytest.approx(75.0 / 65.0)
        assert doc["stages"]["spec_gate"]["share_of_total_tokens"]["value"] == pytest.approx(
            120.0 / 175.0
        )
        assert doc["stages"]["builder"]["share_of_total_cost"]["value"] == pytest.approx(
            0.00006 / 0.00018
        )
    finally:
        store.close()


def test_failed_run_records_failure_classification_retries_repair_and_unknown_billing(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path, status="failed", error_code="gate_failed")
    try:
        _gates(store, {"G3": "fail"})
        call_builder = _logical_call(store, "builder", 1)
        call_repair = _logical_call(store, "verifier_repair", 1)
        _request(
            store,
            call_builder,
            stage="builder",
            index=1,
            provider="primary",
            model_id="model-primary",
            fail=True,
            reason="initial",
            fallback_index=0,
        )
        _request(
            store,
            call_builder,
            stage="builder",
            index=1,
            provider="opencode",
            model_id="model-a",
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
            reason="provider_fallback",
            fallback_index=1,
        )
        _request(
            store,
            call_repair,
            stage="verifier_repair",
            index=1,
            input_tokens=20,
            output_tokens=10,
            cached_input_tokens=0,
            total_tokens=30,
            reason="initial",
            repair_cycle=1,
        )
        _request(
            store,
            call_repair,
            stage="verifier_repair",
            index=2,
            input_tokens=5,
            output_tokens=2,
            cached_input_tokens=0,
            total_tokens=7,
            reason="schema_retry",
            repair_cycle=1,
        )
        record_trace_event(
            store,
            RUN_ID,
            {
                "stage": "verifier_repair",
                "attempt": 1,
                "event": "gate_result",
                "status": "fail",
                "error_code": "gate_failed",
            },
        )
        record_trace_event(
            store,
            RUN_ID,
            {
                "stage": "builder",
                "attempt": 1,
                "event": "resume",
                "status": "resuming",
            },
        )

        doc = build_run_economics(store, RUN_ID, pricing=_catalog())
        outcome = doc["outcome"]
        assert outcome["success"] is False
        assert outcome["failure_stage"] == "verifier_repair"
        assert outcome["failure_classification"] == "gate_failed"
        assert outcome["manual_interventions"]["resumes"] == 1
        assert outcome["manual_interventions"]["total"] >= 1

        builder = doc["stages"]["builder"]
        assert builder["requests_by_outcome"]["unavailable"] == 1
        assert builder["requests_by_outcome"]["success"] == 1
        assert builder["cost"]["coverage"] == {
            "requests": 2,
            "provider_reported": 0,
            "estimated": 1,
            "zero_marginal": 0,
            "unavailable": 1,
        }
        assert builder["cost"]["status"] == "partial"
        assert builder["fallback_cost"]["accounted"]["value"] == pytest.approx(0.00002)

        repair = doc["stages"]["verifier_repair"]
        assert repair["retry_cost"]["accounted"]["value"] == pytest.approx(0.000009)
        assert repair["repair_cost"]["accounted"]["value"] == pytest.approx(0.000049)
        assert repair["repair_cost"]["status"] == "estimated"
    finally:
        store.close()


def test_interrupted_pending_request_is_reported_unknown_not_zero(tmp_path: Path) -> None:
    store = _store(tmp_path, status="running")
    try:
        call = _logical_call(store, "builder", 1)
        request_id = store.start_model_api_request(
            RUN_ID,
            logical_call_id=call,
            stage="builder",
            model_call_index=1,
            attempt=1,
            scenario="default",
            request_digest="sha256:" + "a" * 64,
            provider="opencode",
            adapter="opencode",
            model_id="model-a",
            reason="initial",
            fallback_index=0,
            repair_cycle=None,
        )
        doc = build_run_economics(store, RUN_ID)
        assert doc["outcome"]["success"] is False
        assert doc["outcome"]["failure_classification"] == "interrupted"
        req = doc["stages"]["builder"]
        assert req["requests_by_outcome"]["interrupted"] == 1
        assert req["usage"]["input_tokens"]["status"] == "unavailable"
        assert req["usage"]["input_tokens"]["value"] is None
        assert req["cost"]["status"] == "unavailable"
        row = store.get_model_api_request(request_id)
        assert row is not None and row["status"] == "pending"
    finally:
        store.close()


def test_legacy_database_without_ledger_is_reconstructed(tmp_path: Path) -> None:
    store = _store(tmp_path, status="completed")
    try:
        _gates(store, {})
        # Simulate a legacy run with only model_calls rows.
        call_id, _ = store.start_model_call(
            RUN_ID, "spec_gate", "default", "sha256:" + "b" * 64, "opencode", attempt=1
        )
        store.complete_model_call(call_id, {"structured": {"findings": []}}, 12, 3, "stop", 500)
        doc = build_run_economics(
            store, RUN_ID, legacy_overrides={"model_id": "model-a", "provider": "opencode"}
        )
        assert doc["measurement"]["request_source"] == "legacy_reconstruction"
        assert doc["model"]["ids"] == ["model-a"]
        stage = doc["stages"]["spec_gate"]
        assert stage["api_requests"] == 1
        assert stage["usage"]["input_tokens"] == {
            "value": 12.0,
            "status": "measured",
            "reason": None,
        }
        assert stage["usage"]["cached_input_tokens"]["status"] == "unavailable"
        assert stage["cost"]["status"] == "unavailable"
        assert doc["context"]["caf"]["status"] == "unavailable"
    finally:
        store.close()


def test_acceptance_file_and_missing_acceptance_are_explicit(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        doc = build_run_economics(store, RUN_ID)
        assert doc["acceptance"]["status"] == "unavailable"
        assert doc["acceptance"]["reason"] == "independent_acceptance_unavailable"

        path = tmp_path / "acceptance.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": "1",
                    "records": [
                        {
                            "run_id": RUN_ID,
                            "accepted": True,
                            "quality_score": 7.5,
                            "quality_threshold": 7.0,
                            "reviewer": "independent-reviewer",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        loaded = load_acceptance_file(path)
        doc = build_run_economics(store, RUN_ID, acceptance=loaded)
        assert doc["acceptance"]["status"] == "accepted"
        assert doc["acceptance"]["quality_score"] == 7.5
        assert doc["acceptance"]["meets_quality_threshold"] is True
    finally:
        store.close()


def test_write_economics_files_writes_redacted_json_and_markdown(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        call = _logical_call(store, "spec_gate", 1)
        _request(store, call, stage="spec_gate", index=1, cached_input_tokens=40)
        doc = build_run_economics(store, RUN_ID, pricing=_catalog())
        assert "## Outcome" in render_economics_markdown(doc)
        json_path, md_path = write_economics_files(
            tmp_path / RUN_ID,
            store,
            RUN_ID,
            pricing=_catalog(),
            redactor=Redactor(secret_values=["secret-token-value"]),
        )
        assert json.loads(json_path.read_text(encoding="utf-8"))["run_id"] == RUN_ID
        assert "secret-token-value" not in md_path.read_text(encoding="utf-8")
        assert json_path.name == "economics.json"
        assert md_path.name == "economics.md"
    finally:
        store.close()


def test_markdown_rendering_handles_unavailable_metrics() -> None:
    doc = {
        "schema_version": "1",
        "run_id": RUN_ID,
        "mode": "live",
        "status": "failed",
        "outcome": {
            "success": False,
            "failure_stage": "verifier_repair",
            "failure_classification": "gate_failed",
            "manual_interventions": {"total": 0, "human_decisions": 0, "resumes": 0},
            "repair_attempts": 0,
            "schema_retries": 0,
        },
        "measurement": {"request_source": "ledger", "warnings": []},
        "wall_clock": {"value": None, "status": "unavailable", "reason": "no_wall_clock"},
        "totals": {
            "logical_calls": 0,
            "api_requests": 0,
            "requests_by_outcome": {},
            "usage": {"input_tokens": {"value": None, "status": "unavailable"}},
            "cost": {
                "status": "unavailable",
                "accounted": {"value": None, "status": "unavailable", "reason": "no_requests"},
            },
            "context": {},
        },
        "stages": {},
        "acceptance": {"status": "unavailable", "reason": "independent_acceptance_unavailable"},
    }
    text = render_economics_markdown(doc)
    assert "unavailable" in text.lower()
    assert "verifier_repair" in text
