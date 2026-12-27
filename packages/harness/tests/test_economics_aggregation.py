from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from factory_harness.economics.aggregation import (
    build_run_economics,
    load_acceptance_file,
)
from factory_harness.economics.cohort import aggregate_cohort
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


def _set_legacy_boundary(store: RunStore, boundary: int) -> None:
    with sqlite3.connect(store.path) as conn:
        conn.execute(
            """
            INSERT INTO run_migration_state (run_id, legacy_model_call_max_id, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET
                legacy_model_call_max_id = excluded.legacy_model_call_max_id
            """,
            (RUN_ID, boundary, "2026-12-27T12:00:00Z"),
        )
        conn.execute("DELETE FROM legacy_model_calls WHERE run_id = ?", (RUN_ID,))
        conn.execute(
            """
            INSERT INTO legacy_model_calls (
                id, run_id, stage, attempt, model_call_index, scenario,
                request_digest, adapter, status, tokens_in, tokens_out,
                finish_reason, error_code, duration_ms, created_at
            )
            SELECT id, run_id, stage, attempt, model_call_index, scenario,
                   request_digest, adapter, status, tokens_in, tokens_out,
                   finish_reason, error_code, duration_ms, created_at
            FROM model_calls
            WHERE run_id = ? AND id <= ?
            """,
            (RUN_ID, boundary),
        )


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


def test_interrupted_subscription_request_is_not_complete_known_cost(tmp_path: Path) -> None:
    store = _store(tmp_path, status="running")
    try:
        call = _logical_call(store, "builder", 1)
        store.start_model_api_request(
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
        subscription = PricingEntry(
            provider="opencode",
            model_id="model-a",
            billing_mode="subscription",
            per_request=5.0,
            source="test-plan",
        )
        catalog = PricingCatalog(pricing_version="v1", source="test-plan", entries=[subscription])
        doc = build_run_economics(store, RUN_ID, pricing=catalog)
        cost = doc["totals"]["cost"]
        assert cost["accounted"]["status"] == "unavailable"
        assert cost["accounted"]["value"] is None
        assert cost["accounted"]["reason"] == "billing_uncertainty_unresolved"
        assert cost["estimated"]["value"] == pytest.approx(5.0)
        assert cost["status"] == "unavailable"
        assert "billing_uncertainty_present" in doc["measurement"]["warnings"]
    finally:
        store.close()


def test_interrupted_request_with_zero_allocation_and_positive_marginal_is_accounted_unknown(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path, status="running")
    try:
        call = _logical_call(store, "builder", 1)
        store.start_model_api_request(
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
        entry = PricingEntry(
            provider="opencode",
            model_id="model-a",
            billing_mode="subscription",
            per_request=2.0,
            allocated_per_request=0.0,
            source="test-plan",
        )
        catalog = PricingCatalog(pricing_version="v1", source="test-plan", entries=[entry])
        doc = build_run_economics(store, RUN_ID, pricing=catalog)
        accounted = doc["totals"]["cost"]["accounted"]
        assert accounted["status"] == "unavailable"
        assert accounted["reason"] == "billing_uncertainty_unresolved"
        assert accounted["value"] is None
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
        _set_legacy_boundary(store, call_id)
        doc = build_run_economics(
            store, RUN_ID, legacy_overrides={"model_id": "model-a", "provider": "opencode"}
        )
        assert doc["measurement"]["request_source"] == "legacy_reconstruction"
        assert doc["model"]["ids"] == ["model-a"]
        stage = doc["stages"]["spec_gate"]
        assert stage["api_requests"] == 1
        assert stage["usage"]["input_tokens"] == {
            "value": 12.0,
            "status": "estimated",
            "reason": None,
        }
        assert stage["usage"]["cached_input_tokens"]["status"] == "unavailable"
        assert doc["measurement"]["legacy_proxy_requests"] == 1
        assert doc["measurement"]["physical_request_count_status"] == "unverified"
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


def test_migration_plus_resume_keeps_pre_upgrade_consumption(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        for stage, call_index, tokens_in, tokens_out in (
            ("spec_gate", 1, 10, 2),
            ("planner", 1, 20, 3),
        ):
            call_id, _ = store.start_model_call(
                RUN_ID, stage, "default", f"sha256:{call_index:064x}", "opencode", attempt=1
            )
            store.complete_model_call(
                call_id, {"structured": {"ok": True}}, tokens_in, tokens_out, "stop", 100
            )
        _set_legacy_boundary(store, 2)
        builder_call = _logical_call(store, "builder", 1)
        _request(
            store,
            builder_call,
            stage="builder",
            index=1,
            input_tokens=30,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=35,
        )
        doc = build_run_economics(
            store,
            RUN_ID,
            pricing=_catalog(),
            legacy_overrides={"model_id": "model-a", "provider": "opencode"},
        )
        assert doc["measurement"]["request_source"] == "mixed_ledger_and_legacy"
        assert doc["measurement"]["legacy_proxy_requests"] == 2
        assert "mixed_pre_v2_and_v2_accounting" in doc["measurement"]["warnings"]
        assert {"spec_gate", "planner", "builder"} <= set(doc["stages"])
        assert doc["totals"]["usage"]["input_tokens"]["value"] == pytest.approx(60.0)
        assert doc["totals"]["usage"]["output_tokens"]["value"] == pytest.approx(10.0)
        assert doc["totals"]["usage"]["input_tokens"]["status"] == "estimated"
        assert doc["totals"]["cost"]["accounted"]["status"] == "partial"
        assert doc["totals"]["cost"]["accounted"]["value"] == pytest.approx(0.00004)
        origins = [item["record_origin"] for item in doc["requests"]]
        assert origins.count("legacy_reconstruction") == 2
        assert origins.count("ledger") == 1
        assert len(doc["requests"]) == 3
    finally:
        store.close()


def test_resumed_pre_upgrade_pending_call_keeps_interrupted_uncertainty(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        pending_call, _ = store.start_model_call(
            RUN_ID, "builder", "default", "sha256:" + "c" * 64, "opencode", attempt=1
        )
        _set_legacy_boundary(store, pending_call)
        # Simulate v2 resume overwriting the same logical model_calls row, then
        # recording a new physical request linked to that logical call.
        store.restart_model_call(
            pending_call,
            scenario="default",
            request_digest="sha256:" + "c" * 64,
            adapter="opencode",
            attempt=2,
        )
        store.complete_model_call(pending_call, {"structured": {"ok": True}}, 10, 5, "stop", 200)
        _request(
            store,
            pending_call,
            stage="builder",
            index=1,
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
            reason="resume_recovery",
        )
        doc = build_run_economics(store, RUN_ID)
        assert doc["measurement"]["request_source"] == "mixed_ledger_and_legacy"
        assert doc["measurement"]["legacy_proxy_requests"] == 1
        origins = [item["record_origin"] for item in doc["requests"]]
        assert origins.count("legacy_reconstruction") == 1
        assert origins.count("ledger") == 1
        statuses = [item["status"] for item in doc["requests"]]
        assert statuses.count("interrupted") == 1
        assert statuses.count("completed") == 1
        legacy = next(
            item for item in doc["requests"] if item["record_origin"] == "legacy_reconstruction"
        )
        assert legacy["billing_status"] == "unknown"
        assert legacy["usage"]["input_tokens"] is None
        assert doc["totals"]["usage"]["input_tokens"]["status"] == "partial"
        assert doc["totals"]["cost"]["accounted"]["status"] == "unavailable"
    finally:
        store.close()


def test_legacy_zero_tokens_stay_unavailable_and_provenance_is_redacted(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path, status="completed")
    try:
        _gates(store, {})
        call_id, _ = store.start_model_call(
            RUN_ID, "spec_gate", "default", "sha256:" + "e" * 64, "opencode", attempt=1
        )
        store.complete_model_call(call_id, {"structured": {"ok": True}}, 12, 0, "stop", 100)
        _set_legacy_boundary(store, call_id)
        doc = build_run_economics(
            store,
            RUN_ID,
            legacy_overrides={
                "model_id": "/home/alice/model",
                "provider": "https://example.com/provider",
                "source": "/home/alice/attribution.json",
            },
        )
        assert len(doc["model"]["ids"]) == 1
        assert doc["model"]["ids"][0].startswith("redacted_reference_")
        assert len(doc["model"]["providers"]) == 1
        assert doc["model"]["providers"][0].startswith("redacted_reference_")
        assert doc["model"]["attribution_source"].startswith("redacted_reference_")
        audit = doc["requests"][0]
        assert audit["model_id"].startswith("redacted_reference_")
        assert audit["provider"].startswith("redacted_reference_")
        assert audit["usage"]["input_tokens"] == 12
        assert audit["usage"]["output_tokens"] is None
        assert audit["usage"]["total_tokens"] is None
        assert doc["totals"]["usage"]["input_tokens"]["value"] == pytest.approx(12.0)
        assert doc["totals"]["usage"]["output_tokens"]["status"] == "unavailable"
        assert doc["totals"]["usage"]["total_tokens"]["status"] == "unavailable"
        assert "/home/alice" not in json.dumps(doc)
        assert "https://example.com" not in json.dumps(doc)
    finally:
        store.close()


def test_v2_logical_replay_row_without_ledger_link_is_not_counted_as_request(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        call = _logical_call(store, "spec_gate", 1)
        _request(
            store,
            call,
            stage="spec_gate",
            index=1,
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
        )
        # A fresh v2 duplicate-replay logical row has no ledger row and no migration
        # boundary entry; it must not be mistaken for a pre-upgrade physical proxy.
        replay_call, _ = store.start_model_call(
            RUN_ID, "spec_gate", "default", "sha256:" + "d" * 64, "opencode", attempt=2
        )
        store.complete_model_call(replay_call, {"structured": {"ok": True}}, 10, 5, "stop", 5)
        doc = build_run_economics(store, RUN_ID)
        assert doc["measurement"]["request_source"] == "ledger"
        assert doc["measurement"]["legacy_proxy_requests"] == 0
        assert doc["totals"]["api_requests"] == 1
        assert len(doc["requests"]) == 1
        assert doc["totals"]["usage"]["input_tokens"]["value"] == pytest.approx(10.0)
        assert doc["totals"]["logical_calls"] == 2
    finally:
        store.close()


def test_existing_v2_upgrade_preserves_pre_boundary_legacy_rows(tmp_path: Path) -> None:
    store = _store(tmp_path / "mixed")
    try:
        _gates(store, {})
        legacy_call, _ = store.start_model_call(
            RUN_ID, "spec_gate", "default", "sha256:" + "a" * 64, "opencode", attempt=1
        )
        store.complete_model_call(legacy_call, {"structured": {"ok": True}}, 100, 15, "stop", 100)
        v2_call = _logical_call(store, "builder", 1)
        _request(
            store,
            v2_call,
            stage="builder",
            index=1,
            input_tokens=4,
            output_tokens=1,
            cached_input_tokens=0,
            total_tokens=5,
        )
    finally:
        store.close()
    with sqlite3.connect(tmp_path / "mixed" / RUN_ID / "state.sqlite3") as conn:
        conn.execute("DELETE FROM run_migration_state")
        conn.execute("DELETE FROM legacy_model_calls")
    reopened = RunStore(tmp_path / "mixed" / RUN_ID / "state.sqlite3")
    try:
        doc = build_run_economics(
            reopened,
            RUN_ID,
            legacy_overrides={"model_id": "model-a", "provider": "opencode"},
        )
        assert doc["measurement"]["request_source"] == "mixed_ledger_and_legacy"
        assert doc["measurement"]["legacy_proxy_requests"] == 1
        assert doc["totals"]["usage"]["input_tokens"]["value"] == pytest.approx(104.0)
        assert doc["totals"]["usage"]["output_tokens"]["value"] == pytest.approx(16.0)
        assert doc["totals"]["usage"]["total_tokens"]["value"] == pytest.approx(120.0)
        origins = [item["record_origin"] for item in doc["requests"]]
        assert origins.count("legacy_reconstruction") == 1
        assert origins.count("ledger") == 1
    finally:
        reopened.close()


def test_existing_v2_pending_legacy_call_is_snapshotted_on_upgrade(tmp_path: Path) -> None:
    store = _store(tmp_path / "pending", status="running")
    try:
        pending_call, _ = store.start_model_call(
            RUN_ID, "builder", "default", "sha256:" + "b" * 64, "opencode", attempt=1
        )
    finally:
        store.close()
    with sqlite3.connect(tmp_path / "pending" / RUN_ID / "state.sqlite3") as conn:
        conn.execute("DELETE FROM run_migration_state")
        conn.execute("DELETE FROM legacy_model_calls")
    reopened = RunStore(tmp_path / "pending" / RUN_ID / "state.sqlite3")
    try:
        assert reopened.legacy_model_call_boundary(RUN_ID) == pending_call
        snapshot = reopened.list_legacy_model_calls(RUN_ID)
        assert len(snapshot) == 1
        assert snapshot[0]["status"] == "pending"
        doc = build_run_economics(reopened, RUN_ID)
        assert doc["measurement"]["request_source"] == "legacy_reconstruction"
        assert doc["requests"][0]["status"] == "interrupted"
        assert doc["requests"][0]["billing_status"] == "unknown"
    finally:
        reopened.close()


def test_existing_v2_recovered_pre_upgrade_pending_remains_unverified(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path / "recovered")
    try:
        _gates(store, {})
        call_id, _ = store.start_model_call(
            RUN_ID, "builder", "default", "sha256:" + "f" * 64, "opencode", attempt=1
        )
        store.complete_model_call(call_id, {"structured": {"ok": True}}, 10, 5, "stop", 100)
        _request(
            store,
            call_id,
            stage="builder",
            index=1,
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
            reason="resume_recovery",
        )
    finally:
        store.close()
    with sqlite3.connect(tmp_path / "recovered" / RUN_ID / "state.sqlite3") as conn:
        conn.execute("DELETE FROM run_migration_state")
        conn.execute("DELETE FROM legacy_model_calls")
    reopened = RunStore(tmp_path / "recovered" / RUN_ID / "state.sqlite3")
    try:
        assert reopened.legacy_unrecoverable_attempts(RUN_ID) == 1
        doc = build_run_economics(
            reopened,
            RUN_ID,
            pricing=_catalog(),
            legacy_overrides={"model_id": "model-a", "provider": "opencode"},
        )
        assert doc["measurement"]["request_source"] == "mixed_ledger_and_legacy"
        assert doc["measurement"]["legacy_proxy_requests"] == 1
        assert doc["measurement"]["physical_request_count_status"] == "unverified"
        assert "legacy_pre_upgrade_attempt_unrecoverable" in doc["measurement"]["warnings"]
        statuses = [item["status"] for item in doc["requests"]]
        assert statuses.count("interrupted") == 1
        assert statuses.count("completed") == 1
        legacy = next(
            item for item in doc["requests"] if item["record_origin"] == "legacy_reconstruction"
        )
        assert legacy["billing_status"] == "unknown"
        assert legacy["error_code"] == "interrupted_pre_upgrade_unrecoverable"
        assert legacy["usage"]["input_tokens"] is None
        assert doc["totals"]["usage"]["input_tokens"]["status"] == "partial"
        assert doc["totals"]["cost"]["accounted"]["status"] == "partial"
        assert doc["totals"]["cost"]["accounted"]["reason"] is not None

        free_catalog = PricingCatalog(
            pricing_version="free-v1",
            source="test",
            entries=[
                PricingEntry(
                    provider="opencode",
                    model_id="model-a",
                    billing_mode="free",
                    source="test",
                )
            ],
        )
        free_doc = build_run_economics(
            reopened,
            RUN_ID,
            pricing=free_catalog,
            legacy_overrides={"model_id": "model-a", "provider": "opencode"},
        )
        free_accounted = free_doc["totals"]["cost"]["accounted"]
        assert free_accounted["status"] == "partial"
        assert free_accounted["reason"] == "incomplete_cost_coverage"
        assert free_doc["totals"]["cost"]["coverage"]["unavailable"] == 1
    finally:
        reopened.close()


def test_pseudonyms_are_stable_between_per_run_and_cohort_without_attribution(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        call_id, _ = store.start_model_call(
            RUN_ID, "spec_gate", "default", "sha256:" + "3" * 64, "opencode", attempt=1
        )
        store.complete_model_call(call_id, {"structured": {"ok": True}}, 10, 5, "stop", 100)
        _set_legacy_boundary(store, call_id)
        doc = build_run_economics(
            store,
            RUN_ID,
            legacy_overrides={"model_id": "org/model", "provider": "opencode"},
        )
        model_id = doc["model"]["ids"][0]
        assert model_id.startswith("redacted_reference_")
        cohort = aggregate_cohort([doc])
        assert cohort["runs"][0]["model_ids"] == [model_id]
        assert list(cohort["by_model"]) == [model_id]
    finally:
        store.close()


def test_existing_v2_state_row_gets_unrecoverable_count_after_column_upgrade(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path / "state-row")
    try:
        _gates(store, {})
        call_id, _ = store.start_model_call(
            RUN_ID, "builder", "default", "sha256:" + "1" * 64, "opencode", attempt=1
        )
        store.complete_model_call(call_id, {"structured": {"ok": True}}, 10, 5, "stop", 100)
        _request(
            store,
            call_id,
            stage="builder",
            index=1,
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
            reason="resume_recovery",
        )
    finally:
        store.close()
    with sqlite3.connect(tmp_path / "state-row" / RUN_ID / "state.sqlite3") as conn:
        conn.execute("ALTER TABLE run_migration_state DROP COLUMN unrecoverable_legacy_attempts")
    reopened = RunStore(tmp_path / "state-row" / RUN_ID / "state.sqlite3")
    try:
        assert reopened.legacy_model_call_boundary(RUN_ID) == 0
        assert reopened.legacy_unrecoverable_attempts(RUN_ID) == 1
        doc = build_run_economics(
            reopened,
            RUN_ID,
            legacy_overrides={"model_id": "model-a", "provider": "opencode"},
        )
        assert doc["measurement"]["request_source"] == "mixed_ledger_and_legacy"
        assert doc["measurement"]["physical_request_count_status"] == "unverified"
        assert "legacy_pre_upgrade_attempt_unrecoverable" in doc["measurement"]["warnings"]
    finally:
        reopened.close()


def test_state_upgrade_does_not_double_count_snapshot_and_resume_recovery(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path / "snapshot-state")
    try:
        _gates(store, {})
        pending_call, _ = store.start_model_call(
            RUN_ID, "builder", "default", "sha256:" + "4" * 64, "opencode", attempt=1
        )
        _set_legacy_boundary(store, pending_call)
        store.restart_model_call(
            pending_call,
            scenario="default",
            request_digest="sha256:" + "4" * 64,
            adapter="opencode",
            attempt=2,
        )
        store.complete_model_call(pending_call, {"structured": {"ok": True}}, 10, 5, "stop", 100)
        _request(
            store,
            pending_call,
            stage="builder",
            index=1,
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
            reason="resume_recovery",
        )
    finally:
        store.close()
    with sqlite3.connect(tmp_path / "snapshot-state" / RUN_ID / "state.sqlite3") as conn:
        conn.execute("ALTER TABLE run_migration_state DROP COLUMN unrecoverable_legacy_attempts")
    reopened = RunStore(tmp_path / "snapshot-state" / RUN_ID / "state.sqlite3")
    try:
        assert reopened.legacy_unrecoverable_attempts(RUN_ID) == 0
        doc = build_run_economics(reopened, RUN_ID)
        assert doc["measurement"]["request_source"] == "mixed_ledger_and_legacy"
        assert doc["measurement"]["legacy_proxy_requests"] == 1
        assert len(doc["requests"]) == 2
        statuses = [item["status"] for item in doc["requests"]]
        assert statuses.count("interrupted") == 1
        assert statuses.count("completed") == 1
        assert "legacy_pre_upgrade_attempt_unrecoverable" not in doc["measurement"]["warnings"]
        legacy = next(
            item for item in doc["requests"] if item["record_origin"] == "legacy_reconstruction"
        )
        assert legacy["error_code"] == "interrupted_unknown"
    finally:
        reopened.close()


def test_legacy_proxy_cost_stays_unverified_under_free_pricing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        call_id, _ = store.start_model_call(
            RUN_ID, "spec_gate", "default", "sha256:" + "2" * 64, "opencode", attempt=1
        )
        store.complete_model_call(call_id, {"structured": {"ok": True}}, 10, 5, "stop", 100)
        _set_legacy_boundary(store, call_id)
        free_catalog = PricingCatalog(
            pricing_version="free-v1",
            source="test",
            entries=[
                PricingEntry(
                    provider="opencode",
                    model_id="model-a",
                    billing_mode="free",
                    source="test",
                )
            ],
        )
        doc = build_run_economics(
            store,
            RUN_ID,
            pricing=free_catalog,
            legacy_overrides={"model_id": "model-a", "provider": "opencode"},
        )
        accounted = doc["totals"]["cost"]["accounted"]
        assert accounted["status"] == "unavailable"
        assert accounted["reason"] == "legacy_cost_coverage_unverified"
        assert doc["totals"]["cost"]["coverage"]["unavailable"] == 1
        assert doc["totals"]["cost"]["coverage"]["zero_marginal"] == 0
    finally:
        store.close()


def test_fresh_v2_resume_recovery_request_is_not_marked_unrecoverable(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        call_id = _logical_call(store, "builder", 1)
        _request(
            store,
            call_id,
            stage="builder",
            index=1,
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
            reason="resume_recovery",
        )
        assert store.legacy_unrecoverable_attempts(RUN_ID) == 0
        doc = build_run_economics(store, RUN_ID)
        assert doc["measurement"]["request_source"] == "ledger"
        assert doc["measurement"]["legacy_proxy_requests"] == 0
        assert doc["measurement"]["physical_request_count_status"] == "verified"
        assert len(doc["requests"]) == 1
        assert "legacy_pre_upgrade_attempt_unrecoverable" not in doc["measurement"]["warnings"]
    finally:
        store.close()


def test_fresh_v2_logical_row_without_ledger_is_not_a_legacy_proxy(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        _logical_call(store, "spec_gate", 1)
        assert store.legacy_model_call_boundary(RUN_ID) == 0
        doc = build_run_economics(store, RUN_ID)
        assert doc["measurement"]["request_source"] == "ledger"
        assert doc["measurement"]["legacy_proxy_requests"] == 0
        assert doc["requests"] == []
        assert doc["totals"]["api_requests"] == 0
        assert doc["totals"]["logical_calls"] == 1
    finally:
        store.close()
    reopened = RunStore(tmp_path / RUN_ID / "state.sqlite3")
    try:
        assert reopened.legacy_model_call_boundary(RUN_ID) == 0
        doc = build_run_economics(reopened, RUN_ID)
        assert doc["measurement"]["request_source"] == "ledger"
        assert doc["measurement"]["legacy_proxy_requests"] == 0
    finally:
        reopened.close()


def test_request_audit_trail_and_unsafe_provenance_are_redacted(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        call = _logical_call(store, "spec_gate", 1)
        request_id = _request(
            store,
            call,
            stage="spec_gate",
            index=1,
            cached_input_tokens=40,
            reasoning_tokens=3,
        )
        catalog = PricingCatalog(
            pricing_version="/tmp/pricing/v1",
            source="https://example.com/rates.json",
            entries=[
                PricingEntry(
                    provider="opencode",
                    model_id="model-a",
                    billing_mode="payg",
                    input_per_million=1.0,
                    cached_input_per_million=0.5,
                    output_per_million=2.0,
                    source="/home/alice/card.json",
                )
            ],
        )
        acceptance = {
            RUN_ID: {
                "accepted": True,
                "quality_score": 8.0,
                "reviewer": "https://example.com/reviewer",
            }
        }
        doc = build_run_economics(store, RUN_ID, pricing=catalog, acceptance=acceptance)
        audit = doc["requests"][0]
        assert audit["request_id"] == request_id
        assert audit["provider"] == "opencode"
        assert audit["pricing"]["status"] == "estimated"
        assert audit["pricing"]["pricing_version"].startswith("redacted_reference_")
        assert audit["pricing"]["pricing_source"].startswith("redacted_reference_")
        assert audit["pricing"]["entry_source"].startswith("redacted_reference_")
        assert doc["measurement"]["pricing_source"].startswith("redacted_reference_")
        assert doc["measurement"]["pricing_version"].startswith("redacted_reference_")
        assert doc["acceptance"]["reviewer"].startswith("redacted_reference_")

        json_path, md_path = write_economics_files(
            tmp_path / RUN_ID, store, RUN_ID, pricing=catalog, acceptance=acceptance
        )
        for path in (json_path, md_path):
            text = path.read_text(encoding="utf-8")
            assert "/tmp/" not in text
            assert "/home/" not in text
            assert "https://" not in text
            assert "redacted_reference" in text
    finally:
        store.close()


def test_unfinished_stage_span_makes_wall_time_partial_and_kpi_unavailable(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        span = store.start_operation_span(
            RUN_ID, stage="spec_gate", operation="stage", name="spec_gate"
        )
        store.finish_operation_span(span, status="pass", duration_ms=1000)
        store.start_operation_span(RUN_ID, stage="builder", operation="stage", name="builder")
        doc = build_run_economics(store, RUN_ID)
        wall = doc["totals"]["wall_clock"]
        assert wall["status"] == "partial"
        assert wall["value"] == pytest.approx(1.0)
        cohort = aggregate_cohort([doc])
        kpi = cohort["kpis"]["time_per_successful_service"]
        assert kpi["status"] == "unavailable"
        assert kpi["reason"] == "time_incomplete"
        assert kpi["value"] is None
    finally:
        store.close()


def test_stale_metrics_wall_clock_cannot_understate_completed_stage_spans(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        for stage, duration_ms in (("spec_gate", 4000), ("builder", 7000)):
            span = store.start_operation_span(RUN_ID, stage=stage, operation="stage", name=stage)
            store.finish_operation_span(span, status="pass", duration_ms=duration_ms)
        (tmp_path / RUN_ID / "metrics.json").write_text(
            json.dumps({"wall_clock_s": 1.0, "status": "running"}),
            encoding="utf-8",
        )
        doc = build_run_economics(store, RUN_ID)
        wall = doc["totals"]["wall_clock"]
        assert wall["status"] == "measured"
        assert wall["value"] == pytest.approx(11.0)
    finally:
        store.close()


def test_release_span_is_reported_and_missing_release_span_is_unavailable(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path / "with-release")
    try:
        _gates(store, {})
        stage_span = store.start_operation_span(
            RUN_ID, stage="release_verify", operation="stage", name="release_verify"
        )
        store.finish_operation_span(stage_span, status="pass", duration_ms=1000)
        release_span = store.start_operation_span(
            RUN_ID, stage="release_verify", operation="release", name="local"
        )
        store.finish_operation_span(release_span, status="pass", duration_ms=300)
        doc = build_run_economics(store, RUN_ID)
        release = doc["stages"]["release_verify"]
        assert release["gate_duration"]["value"] == pytest.approx(0.3)
        assert release["operation_duration"]["value"] == pytest.approx(0.3)
        assert release["gate_duration"]["status"] == "measured"
    finally:
        store.close()

    store = _store(tmp_path / "without-release")
    try:
        _gates(store, {})
        stage_span = store.start_operation_span(
            RUN_ID, stage="release_verify", operation="stage", name="release_verify"
        )
        store.finish_operation_span(stage_span, status="pass", duration_ms=1000)
        doc = build_run_economics(store, RUN_ID)
        release = doc["stages"]["release_verify"]
        assert release["gate_duration"]["status"] == "unavailable"
        assert release["gate_duration"]["reason"] == "release_spans_unavailable"
    finally:
        store.close()


def test_counter_events_are_accounted_when_checkpoints_lag(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        store.commit_step(
            RUN_ID,
            "builder",
            "stage_result",
            {"repair_attempts": 1, "schema_retries": 0},
            0,
        )
        store.record_counter_event(RUN_ID, "repair_attempt", stage="verifier_repair")
        store.record_counter_event(RUN_ID, "repair_attempt", stage="verifier_repair")
        store.record_counter_event(RUN_ID, "schema_retry", stage="builder")
        doc = build_run_economics(store, RUN_ID)
        assert doc["outcome"]["repair_attempts"] == 2
        assert doc["outcome"]["schema_retries"] == 1
    finally:
        store.close()


def test_mixed_pricing_units_are_grouped_and_not_summed_blindly(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        call = _logical_call(store, "spec_gate", 1)
        _request(
            store,
            call,
            stage="spec_gate",
            index=1,
            provider="p1",
            model_id="m1",
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
        )
        _request(
            store,
            call,
            stage="spec_gate",
            index=2,
            provider="p2",
            model_id="m2",
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
        )
        _request(
            store,
            call,
            stage="spec_gate",
            index=3,
            provider="p3",
            model_id="m3",
            input_tokens=1,
            output_tokens=0,
            cached_input_tokens=0,
            total_tokens=1,
        )
        _request(
            store,
            call,
            stage="spec_gate",
            index=4,
            provider="p4",
            model_id="m4",
            input_tokens=1,
            output_tokens=0,
            cached_input_tokens=0,
            total_tokens=1,
        )
        catalog = PricingCatalog(
            pricing_version="mixed-v1",
            source="test",
            entries=[
                PricingEntry(
                    provider="p1",
                    model_id="m1",
                    billing_mode="payg",
                    input_per_million=1.0,
                    cached_input_per_million=0.5,
                    output_per_million=2.0,
                ),
                PricingEntry(
                    provider="p2",
                    model_id="m2",
                    billing_mode="credit",
                    currency="credits",
                    input_per_million=2.0,
                    output_per_million=4.0,
                    credit_usd_value=0.25,
                ),
                PricingEntry(
                    provider="p3",
                    model_id="m3",
                    billing_mode="subscription",
                    per_request=0.01,
                    quota_per_request=2.0,
                    quota_unit="requests",
                ),
                PricingEntry(
                    provider="p4",
                    model_id="m4",
                    billing_mode="subscription",
                    per_request=0.02,
                    quota_per_request=5.0,
                    quota_unit="tokens",
                ),
            ],
        )
        doc = build_run_economics(store, RUN_ID, pricing=catalog)
        cost = doc["totals"]["cost"]
        assert set(cost["marginal_by_currency"]) == {"USD", "credits"}
        assert cost["marginal_by_currency"]["credits"]["value"] == pytest.approx(0.00004)
        assert cost["credit_by_currency"]["credits"]["value"] == pytest.approx(0.00004)
        assert cost["credit_consumption"]["unit"] == "credits"
        assert set(cost["quota_by_unit"]) == {"requests", "tokens"}
        assert cost["quota_consumption"]["status"] == "unavailable"
        assert cost["quota_consumption"]["reason"] == "mixed_quota_units"
        assert cost["accounted"]["status"] == "estimated"
        assert cost["accounted"]["value"] == pytest.approx(0.03003)
    finally:
        store.close()


def test_unsafe_currency_and_quota_labels_do_not_merge_cost_groups(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    try:
        _gates(store, {})
        call = _logical_call(store, "spec_gate", 1)
        _request(
            store,
            call,
            stage="spec_gate",
            index=1,
            provider="p1",
            model_id="m1",
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
        )
        _request(
            store,
            call,
            stage="spec_gate",
            index=2,
            provider="p2",
            model_id="m2",
            input_tokens=10,
            output_tokens=5,
            cached_input_tokens=0,
            total_tokens=15,
        )
        catalog = PricingCatalog(
            pricing_version="unsafe-labels-v1",
            source="test",
            entries=[
                PricingEntry(
                    provider="p1",
                    model_id="m1",
                    billing_mode="subscription",
                    currency="/home/alice/currency-a",
                    per_request=0.01,
                    quota_per_request=2.0,
                    quota_unit="/home/alice/quota-a",
                ),
                PricingEntry(
                    provider="p2",
                    model_id="m2",
                    billing_mode="subscription",
                    currency="/home/alice/currency-b",
                    per_request=0.02,
                    quota_per_request=5.0,
                    quota_unit="/home/alice/quota-b",
                ),
            ],
        )
        doc = build_run_economics(store, RUN_ID, pricing=catalog)
        cost = doc["totals"]["cost"]
        assert len(cost["marginal_by_currency"]) == 2
        assert all(key.startswith("redacted_reference_") for key in cost["marginal_by_currency"])
        assert len(cost["quota_by_unit"]) == 2
        assert all(key.startswith("redacted_reference_") for key in cost["quota_by_unit"])
        assert cost["quota_consumption"]["status"] == "unavailable"
        assert cost["quota_consumption"]["reason"] == "mixed_quota_units"
        serialized = json.dumps(doc)
        assert "/home/alice" not in serialized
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
