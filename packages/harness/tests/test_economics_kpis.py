from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from factory_harness.economics.cohort import (
    aggregate_cohort,
    aggregate_run_dirs,
    load_model_attribution,
    render_cohort_markdown,
)
from factory_harness.economics.pricing import PricingCatalog, PricingEntry
from factory_harness.economics.provenance import safe_reference
from factory_harness.state.store import RunStore


def _mv(
    value: float | None, status: str = "estimated", reason: str | None = None
) -> dict[str, Any]:
    return {"value": value, "status": status, "reason": reason}


def _cost(
    value: float | None, status: str = "estimated", reason: str | None = None
) -> dict[str, Any]:
    if value is None:
        return {
            "status": status,
            "value": None,
            "reason": reason,
            "accounted": _mv(None, status, reason),
            "coverage": {
                "requests": 1,
                "provider_reported": 0,
                "estimated": 0,
                "zero_marginal": 0,
                "unavailable": 1,
            },
            "pricing_versions": [],
            "pricing_sources": [],
        }
    return {
        "status": status,
        "value": value,
        "reason": reason,
        "accounted": _mv(value, status, reason),
        "coverage": {
            "requests": 1,
            "provider_reported": 0,
            "estimated": 1,
            "zero_marginal": 0,
            "unavailable": 0,
        },
        "pricing_versions": ["v1"],
        "pricing_sources": ["test"],
    }


def _doc(
    run_id: str,
    *,
    created_at: str,
    success: bool,
    model_id: str,
    cost: float | None,
    cost_status: str = "estimated",
    tokens: int | None = 100,
    tokens_status: str = "measured",
    wall: float | None = 10.0,
    repair_cost: float | None = 0.0,
    retry_cost: float | None = 0.0,
    fallback_cost: float | None = 0.0,
    acceptance: dict[str, Any] | None = None,
    service_name: str = "demo",
    spec_digest: str = "sha256:" + "a" * 64,
    factory_version: str = "0.1.0",
    failure_stage: str | None = None,
    failure_classification: str | None = None,
) -> dict[str, Any]:
    cost_bundle = _cost(cost, cost_status, "cost_unavailable" if cost is None else None)
    return {
        "schema_version": "1",
        "run_id": run_id,
        "created_at": created_at,
        "service_name": service_name,
        "spec_digest": spec_digest,
        "mode": "live",
        "factory_version": factory_version,
        "status": "completed" if success else "failed",
        "model": {"ids": [model_id], "providers": ["p"], "attribution_source": "ledger"},
        "outcome": {
            "success": success,
            "failure_stage": failure_stage,
            "failure_classification": failure_classification,
        },
        "measurement": {"warnings": []},
        "wall_clock": _mv(wall, "measured" if wall is not None else "unavailable"),
        "totals": {
            "logical_calls": 1,
            "api_requests": 1,
            "usage": {
                "input_tokens": _mv(float(tokens or 0), tokens_status),
                "output_tokens": _mv(0.0, tokens_status),
                "total_tokens": _mv(
                    float(tokens) if tokens is not None else None,
                    tokens_status,
                    "tokens_unavailable" if tokens is None else None,
                ),
            },
            "cost": cost_bundle,
            "repair_cost": {
                "accounted": _mv(
                    repair_cost, "estimated" if repair_cost is not None else "unavailable"
                ),
                "status": "estimated" if repair_cost is not None else "unavailable",
                "coverage": {},
            },
            "retry_cost": {
                "accounted": _mv(
                    retry_cost, "estimated" if retry_cost is not None else "unavailable"
                ),
                "status": "estimated" if retry_cost is not None else "unavailable",
                "coverage": {},
            },
            "fallback_cost": {
                "accounted": _mv(
                    fallback_cost, "estimated" if fallback_cost is not None else "unavailable"
                ),
                "status": "estimated" if fallback_cost is not None else "unavailable",
                "coverage": {},
            },
            "context": {
                "caf": _mv(2.0, "estimated"),
                "unique_introduced_tokens": _mv(50.0, "estimated"),
            },
        },
        "context": {
            "caf": _mv(2.0, "estimated"),
            "unique_introduced_tokens": _mv(50.0, "estimated"),
        },
        "stages": {
            "builder": {
                "logical_calls": 1,
                "api_requests": 1,
                "usage": {"input_tokens": _mv(float(tokens or 0), tokens_status)},
                "wall_clock": _mv(wall, "measured" if wall is not None else "unavailable"),
                "cost": cost_bundle,
            }
        },
        "acceptance": acceptance
        or {"status": "unavailable", "reason": "independent_acceptance_unavailable"},
    }


def _kpi(cohort: dict[str, Any], name: str) -> dict[str, Any]:
    return cohort["kpis"][name]


def test_kpi_formulas_and_ratios() -> None:
    docs = [
        _doc(
            "run-a",
            created_at="2026-12-27T10:00:00Z",
            success=True,
            model_id="model-a",
            cost=0.0002,
            tokens=100,
            wall=10.0,
            repair_cost=0.00005,
            retry_cost=0.00002,
            acceptance={"status": "accepted", "quality_score": 8.0},
        ),
        _doc(
            "run-b",
            created_at="2026-12-27T11:00:00Z",
            success=False,
            model_id="model-a",
            cost=0.0001,
            tokens=50,
            wall=5.0,
            retry_cost=0.00001,
            failure_stage="builder",
            failure_classification="gate_failed",
        ),
        _doc(
            "run-c",
            created_at="2026-12-27T12:00:00Z",
            success=True,
            model_id="model-b",
            cost=0.0003,
            tokens=100,
            wall=20.0,
            acceptance={"status": "accepted", "quality_score": 6.0},
        ),
    ]
    cohort = aggregate_cohort(docs, quality_threshold=7.0)
    assert cohort["schema_version"] == "1"
    assert cohort["cohort"]["total_attempts"] == 3
    assert cohort["cohort"]["successful_attempts"] == 2
    assert cohort["cohort"]["failed_attempts"] == 1
    assert cohort["cohort"]["first_attempts"] == 2
    assert cohort["cohort"]["accepted_services"] == 2
    assert cohort["cohort"]["quality_services"] == 1
    assert [run["run_id"] for run in cohort["runs"]] == ["run-a", "run-b", "run-c"]
    assert [run["first_attempt"] for run in cohort["runs"]] == [True, False, True]

    cost_attempt = _kpi(cohort, "cost_per_attempt")
    assert cost_attempt["status"] == "estimated"
    assert cost_attempt["value"] == pytest.approx(0.0002)
    assert cost_attempt["numerator"] == pytest.approx(0.0006)
    assert cost_attempt["denominator"] == 3

    cost_success = _kpi(cohort, "cost_per_successful_service")
    assert cost_success["value"] == pytest.approx(0.0003)
    assert cost_success["denominator"] == 2

    cost_accepted = _kpi(cohort, "cost_per_accepted_service")
    assert cost_accepted["value"] == pytest.approx(0.0003)
    assert cost_accepted["denominator"] == 2

    cost_quality = _kpi(cohort, "cost_per_quality_level")
    assert cost_quality["value"] == pytest.approx(0.0006)
    assert cost_quality["denominator"] == 1

    assert _kpi(cohort, "first_pass_success_rate")["value"] == pytest.approx(1.0)
    assert _kpi(cohort, "first_pass_success_rate")["denominator"] == 2
    assert _kpi(cohort, "overall_attempt_success_rate")["value"] == pytest.approx(2.0 / 3.0)
    assert _kpi(cohort, "repair_cost_ratio")["value"] == pytest.approx(0.00005 / 0.0006)
    assert _kpi(cohort, "failure_waste_ratio")["value"] == pytest.approx(0.0001 / 0.0006)
    assert _kpi(cohort, "retry_overhead_ratio")["value"] == pytest.approx(0.00003 / 0.0006)
    assert _kpi(cohort, "tokens_per_successful_service")["value"] == pytest.approx(125.0)
    assert _kpi(cohort, "time_per_successful_service")["value"] == pytest.approx(17.5)

    model_a = cohort["by_model"]["model-a"]
    assert model_a["attempts"] == 2
    assert model_a["successful_attempts"] == 1
    assert model_a["failed_attempts"] == 1
    assert model_a["total_tokens"]["value"] == pytest.approx(150.0)
    assert model_a["stages"]["builder"]["input_tokens"]["value"] == pytest.approx(150.0)
    model_b = cohort["by_model"]["model-b"]
    assert model_b["attempts"] == 1
    assert model_b["successful_attempts"] == 1
    assert model_b["cost"]["value"] == pytest.approx(0.0003)
    assert "Cost per Attempt" in render_cohort_markdown(cohort)


def test_zero_success_and_unavailable_acceptance_metrics_are_explicit() -> None:
    failed = _doc(
        "run-fail",
        created_at="2026-12-27T10:00:00Z",
        success=False,
        model_id="model-a",
        cost=0.1,
        tokens=10,
        wall=1.0,
        failure_stage="builder",
        failure_classification="gate_failed",
    )
    cohort = aggregate_cohort([failed], quality_threshold=7.0)
    assert _kpi(cohort, "cost_per_successful_service")["status"] == "unavailable"
    assert _kpi(cohort, "cost_per_successful_service")["reason"] == "zero_denominator"
    assert _kpi(cohort, "cost_per_accepted_service")["status"] == "unavailable"
    assert (
        _kpi(cohort, "cost_per_accepted_service")["reason"] == "independent_acceptance_unavailable"
    )
    assert _kpi(cohort, "cost_per_quality_level")["status"] == "unavailable"
    assert _kpi(cohort, "cost_per_quality_level")["reason"] == "quality_evidence_unavailable"
    assert _kpi(cohort, "tokens_per_successful_service")["reason"] == "zero_denominator"
    assert _kpi(cohort, "time_per_successful_service")["reason"] == "zero_denominator"
    assert _kpi(cohort, "first_pass_success_rate")["value"] == 0.0
    assert _kpi(cohort, "overall_attempt_success_rate")["value"] == 0.0

    rejected = _doc(
        "run-rejected",
        created_at="2026-12-27T10:00:00Z",
        success=False,
        model_id="model-a",
        cost=0.1,
        acceptance={"status": "rejected", "quality_score": 5.0},
    )
    rejected_cohort = aggregate_cohort([rejected], quality_threshold=7.0)
    assert _kpi(rejected_cohort, "cost_per_accepted_service")["status"] == "unavailable"
    assert _kpi(rejected_cohort, "cost_per_accepted_service")["reason"] == "zero_denominator"
    assert _kpi(rejected_cohort, "cost_per_quality_level")["reason"] == "zero_denominator"

    no_threshold = aggregate_cohort([rejected])
    assert _kpi(no_threshold, "cost_per_quality_level")["reason"] == "quality_threshold_unavailable"


def test_incomplete_cost_tokens_and_time_make_kpis_unavailable() -> None:
    doc = _doc(
        "run-partial",
        created_at="2026-12-27T10:00:00Z",
        success=True,
        model_id="model-a",
        cost=0.1,
        cost_status="partial",
        tokens=50,
        tokens_status="partial",
        wall=None,
        acceptance={"status": "accepted", "quality_score": 8.0},
    )
    cohort = aggregate_cohort([doc], quality_threshold=7.0)
    assert _kpi(cohort, "cost_per_attempt")["status"] == "unavailable"
    assert _kpi(cohort, "cost_per_attempt")["reason"] == "cost_incomplete"
    assert _kpi(cohort, "cost_per_successful_service")["reason"] == "cost_incomplete"
    assert _kpi(cohort, "cost_per_accepted_service")["reason"] == "cost_incomplete"
    assert _kpi(cohort, "cost_per_quality_level")["reason"] == "cost_incomplete"
    assert _kpi(cohort, "tokens_per_successful_service")["status"] == "unavailable"
    assert _kpi(cohort, "time_per_successful_service")["status"] == "unavailable"


def test_duplicate_run_ids_are_rejected_and_partial_by_model_metrics_are_unavailable() -> None:
    first = _doc(
        "run-1",
        created_at="2026-12-27T10:00:00Z",
        success=True,
        model_id="model-a",
        cost=0.1,
        tokens=100,
        wall=10.0,
    )
    duplicate = _doc(
        "run-1",
        created_at="2026-12-27T10:00:00Z",
        success=True,
        model_id="model-a",
        cost=0.1,
        tokens=100,
        wall=10.0,
    )
    with pytest.raises(ValueError, match="duplicate run_id"):
        aggregate_cohort([first, duplicate])

    partial = _doc(
        "run-2",
        created_at="2026-12-27T11:00:00Z",
        success=True,
        model_id="model-a",
        cost=0.2,
        tokens=None,
        tokens_status="unavailable",
        wall=None,
    )
    cohort = aggregate_cohort([first, partial])
    model = cohort["by_model"]["model-a"]
    assert model["tokens_per_successful_service"]["status"] == "unavailable"
    assert model["tokens_per_successful_service"]["value"] is None
    assert model["time_per_successful_service"]["status"] == "unavailable"
    assert model["time_per_successful_service"]["value"] is None
    assert model["context_caf"]["status"] == "unavailable"
    assert model["context_caf"]["value"] is None


def test_unsafe_model_attribution_is_redacted_without_merging_distinct_groups() -> None:
    first = _doc(
        "run-1",
        created_at="2026-12-27T10:00:00Z",
        success=True,
        model_id="model-a",
        cost=0.1,
        tokens=100,
        wall=10.0,
    )
    second = _doc(
        "run-2",
        created_at="2026-12-27T10:05:00Z",
        success=True,
        model_id="model-b",
        cost=0.1,
        tokens=100,
        wall=10.0,
    )
    cohort = aggregate_cohort(
        [first, second],
        model_attribution={
            "run-1": {
                "model_id": "/home/alice/model-a",
                "provider": "https://example.com/provider-a",
                "source": "https://example.com/attribution",
            },
            "run-2": {
                "model_id": "/home/alice/model-b",
                "provider": "https://example.com/provider-b",
                "source": "https://example.com/attribution",
            },
        },
    )
    model_ids = [cohort["runs"][0]["model_ids"][0], cohort["runs"][1]["model_ids"][0]]
    assert all(item.startswith("redacted_reference_") for item in model_ids)
    assert len(set(model_ids)) == 2
    assert len(cohort["by_model"]) == 2
    assert cohort["kpis"]["first_pass_success_rate"]["denominator"] == 2
    markdown = render_cohort_markdown(cohort)
    for text in (json.dumps(cohort), markdown):
        assert "/home/alice" not in text
        assert "https://example.com" not in text
        assert "redacted_reference_" in text


def test_reserved_pseudonym_literal_cannot_collide_with_redacted_identity() -> None:
    pseudonym = safe_reference("/home/alice/model-a")
    assert pseudonym is not None
    assert pseudonym.startswith("redacted_reference_")
    assert safe_reference(pseudonym) != pseudonym
    assert safe_reference("redacted_reference") != "redacted_reference"

    first = _doc(
        "run-1",
        created_at="2026-12-27T10:00:00Z",
        success=True,
        model_id="model-a",
        cost=0.1,
        tokens=100,
        wall=10.0,
    )
    second = _doc(
        "run-2",
        created_at="2026-12-27T10:05:00Z",
        success=True,
        model_id="model-b",
        cost=0.1,
        tokens=100,
        wall=10.0,
    )
    cohort = aggregate_cohort(
        [first, second],
        model_attribution={
            "run-1": {
                "model_id": "/home/alice/model-a",
                "provider": "p",
                "source": "documented",
            },
            "run-2": {
                "model_id": pseudonym,
                "provider": "p",
                "source": "documented",
            },
        },
    )
    keys = [cohort["runs"][0]["model_ids"][0], cohort["runs"][1]["model_ids"][0]]
    assert len(set(keys)) == 2
    assert len(cohort["by_model"]) == 2
    assert cohort["kpis"]["first_pass_success_rate"]["denominator"] == 2


def test_unverified_legacy_physical_coverage_blocks_tokens_per_successful_service() -> None:
    doc = _doc(
        "run-legacy",
        created_at="2026-12-27T10:00:00Z",
        success=True,
        model_id="model-a",
        cost=0.1,
        tokens=100,
        wall=10.0,
    )
    doc["measurement"] = {
        "request_source": "legacy_reconstruction",
        "physical_request_count_status": "unverified",
        "legacy_proxy_requests": 1,
    }
    cohort = aggregate_cohort([doc])
    kpi = cohort["kpis"]["tokens_per_successful_service"]
    assert kpi["status"] == "unavailable"
    assert kpi["reason"] == "physical_coverage_unverified"
    assert kpi["value"] is None
    model_metric = cohort["by_model"]["model-a"]["tokens_per_successful_service"]
    assert model_metric["status"] == "unavailable"
    assert model_metric["reason"] == "physical_coverage_unverified"
    assert cohort["cohort"]["physical_request_count_status"] == "unverified"
    assert cohort["runs"][0]["physical_request_count_status"] == "unverified"


def _make_store_run(tmp_path: Path, run_id: str, *, input_tokens: int, output_tokens: int) -> Path:
    run_dir = tmp_path / run_id
    store = RunStore(run_dir / "state.sqlite3")
    try:
        store.create_run(run_id, "demo", "live", "0.1.0", status="completed")
        store.update_run(run_id, status="completed")
        for gate_id in ("G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"):
            store.record_gate_evidence(
                run_id,
                gate_id=gate_id,
                name=gate_id,
                status="pass",
                required=True,
                started_at="2026-12-27T10:00:00Z",
                finished_at="2026-12-27T10:00:01Z",
                command="gate",
                exit_code=0,
                facts={},
                artifacts=[],
            )
        call_id, _ = store.start_model_call(
            run_id, "spec_gate", "default", "sha256:" + "a" * 64, "opencode", attempt=1
        )
        store.complete_model_call(call_id, {"ok": True}, input_tokens, output_tokens, "stop", 100)
        request_id = store.start_model_api_request(
            run_id,
            logical_call_id=call_id,
            stage="spec_gate",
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
        store.complete_model_api_request(
            request_id,
            outcome="success",
            duration_ms=100,
            billing_status="measured",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=0,
            reasoning_tokens=None,
            total_tokens=input_tokens + output_tokens,
            total_tokens_source="derived",
            usage_source="provider_reported",
            usage_semantics="openai_chat_completions_v1",
        )
    finally:
        store.close()
    return run_dir


def test_aggregate_run_dirs_reprices_without_changing_usage(tmp_path: Path) -> None:
    run_dir = _make_store_run(tmp_path, "run-reprice", input_tokens=100, output_tokens=20)

    def catalog(version: str, input_rate: float, output_rate: float) -> PricingCatalog:
        return PricingCatalog(
            pricing_version=version,
            source="test",
            entries=[
                PricingEntry(
                    provider="opencode",
                    model_id="model-a",
                    billing_mode="payg",
                    input_per_million=input_rate,
                    cached_input_per_million=0.5,
                    output_per_million=output_rate,
                    source="test",
                )
            ],
        )

    first = aggregate_run_dirs([run_dir], pricing=catalog("v1", 1.0, 2.0))
    second = aggregate_run_dirs([run_dir], pricing=catalog("v2", 2.0, 4.0))
    assert _kpi(first, "cost_per_attempt")["value"] == pytest.approx(0.00014)
    assert _kpi(second, "cost_per_attempt")["value"] == pytest.approx(0.00028)
    assert first["runs"][0]["total_tokens"] == 120.0
    assert second["runs"][0]["total_tokens"] == 120.0
    assert first["cohort"]["pricing_versions"] == ["v1"]
    assert second["cohort"]["pricing_versions"] == ["v2"]

    # The ledger row still contains the original measured usage.
    store = RunStore(run_dir / "state.sqlite3")
    try:
        row = store.list_model_api_requests("run-reprice")[0]
        assert row["input_tokens"] == 100
        assert row["output_tokens"] == 20
        assert row["provider_reported_cost"] is None
    finally:
        store.close()


def test_attribution_file_and_documented_model_override(tmp_path: Path) -> None:
    path = tmp_path / "attribution.json"
    path.write_text(
        '{"schema_version":"1","runs":{"run-1":{"model_id":"model-a","provider":"p","source":"documented"}}}',
        encoding="utf-8",
    )
    loaded = load_model_attribution(path)
    assert loaded["run-1"]["model_id"] == "model-a"
    run_dir = _make_store_run(tmp_path, "run-1", input_tokens=10, output_tokens=5)
    cohort = aggregate_run_dirs([run_dir], model_attribution=loaded)
    assert cohort["runs"][0]["model_ids"] == ["model-a"]
    assert cohort["runs"][0]["model_attribution_source"] == "documented"
