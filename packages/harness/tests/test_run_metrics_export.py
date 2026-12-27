from __future__ import annotations

from typing import Any

import httpx
import pytest
from factory_harness.metrics import run_export
from factory_harness.metrics.run_export import (
    PUSHGATEWAY_JOB,
    RunMetricsPushError,
    delete_run_metrics,
    push_run_metrics,
    render_run_metrics,
)
from prometheus_client.parser import text_string_to_metric_families

RUN_ID = "20261227T120000Z-run-a1b2c3"
BASE = {
    "run_id": RUN_ID,
    "model": "model-a+model-b",
    "spec": "pingpong",
}


def _mv(value: float | None, status: str = "measured", reason: str | None = None) -> dict[str, Any]:
    return {"value": value, "status": status, "reason": reason}


def _document() -> dict[str, Any]:
    return {
        "schema_version": "1",
        "run_id": RUN_ID,
        "mode": "scripted",
        "factory_version": "0.4.2",
        "service_name": "pingpong",
        "status": "completed",
        "secret": "TOP-SECRET-VALUE",
        "model": {
            "ids": ["model-b", "model-a"],
            "providers": ["opencode"],
            "attribution_source": "ledger",
        },
        "outcome": {
            "success": True,
            "failure_stage": None,
            "failure_classification": "do-not-leak-field",
            "repair_attempts": 0,
            "schema_retries": 2,
            "manual_interventions": {"total": 0, "human_decisions": 0, "resumes": 0},
            "gates": {
                "G1": "pass",
                "G2": "pass",
                "G3": "fail",
                "G10": "pass",
                "not-a-gate": "pass",
            },
        },
        "measurement": {
            "physical_request_count_status": "verified",
            "warnings": ["no_pricing_catalog"],
        },
        "acceptance": {"status": "accepted", "reviewer": "hidden-reviewer"},
        "wall_clock": _mv(12.5),
        "totals": {
            "logical_calls": 4,
            "requests_by_outcome": {"success": 3, "unavailable": 1},
            "parallel_overlap": _mv(1.25),
            "wall_clock": _mv(12.5),
            "model_api_duration": _mv(5.5),
            "usage": {
                "input_tokens": _mv(100),
                "output_tokens": _mv(20),
                "cached_input_tokens": _mv(40, "partial"),
                "cache_write_tokens": _mv(5),
                "reasoning_tokens": _mv(7, "estimated"),
                "total_tokens": _mv(120),
            },
            "cost": {"accounted": _mv(0.125, "estimated")},
        },
        "stages": {
            "builder": {
                "logical_calls": 2,
                "requests_by_outcome": {"success": 2},
                "wall_clock": _mv(8.0),
                "model_api_duration": _mv(3.5, "partial"),
                "tool_duration": _mv(1.0),
                "gate_duration": _mv(None, "unavailable", "gate_spans_unavailable"),
                "parallel_overlap": _mv(0.5),
                "usage": {
                    "input_tokens": _mv(80),
                    "output_tokens": _mv(15),
                    "cached_input_tokens": _mv(30),
                    "cache_write_tokens": _mv(2),
                    "reasoning_tokens": _mv(None, "unavailable", "usage_field_unavailable"),
                    "total_tokens": _mv(95),
                },
                "cost": {"accounted": _mv(0.1, "estimated")},
            },
            "planner": {
                "logical_calls": 2,
                "requests_by_outcome": {"success": 1},
                "wall_clock": _mv(3.0),
                "model_api_duration": _mv(2.0),
                "tool_duration": _mv(0.5),
                "gate_duration": _mv(0.25),
                "parallel_overlap": _mv(0.0),
                "usage": {
                    "input_tokens": _mv(20),
                    "output_tokens": _mv(5),
                    "cached_input_tokens": _mv(None, "unavailable", "usage_field_unavailable"),
                    "cache_write_tokens": _mv(3),
                    "reasoning_tokens": _mv(1),
                    "total_tokens": _mv(25),
                },
                "cost": {"accounted": _mv(0.025, "estimated")},
            },
        },
        "context": {
            "caf": _mv(1.5, "estimated"),
            "caf_proxy": _mv(2.5, "estimated"),
            "unique_introduced_tokens": _mv(999, "estimated"),
        },
        "cost": {"accounted": _mv(0.125, "estimated")},
    }


def _samples(text: str) -> dict[str, list[tuple[dict[str, str], float]]]:
    result: dict[str, list[tuple[dict[str, str], float]]] = {}
    for family in text_string_to_metric_families(text):
        result[family.name] = [
            (dict(sample.labels), float(sample.value)) for sample in family.samples
        ]
    return result


def _one(
    families: dict[str, list[tuple[dict[str, str], float]]],
    name: str,
    **labels: str,
) -> float:
    matches = [value for sample_labels, value in families.get(name, []) if sample_labels == labels]
    assert len(matches) == 1, (name, labels, matches)
    return matches[0]


def _matching(
    families: dict[str, list[tuple[dict[str, str], float]]],
    name: str,
    **labels: str,
) -> list[float]:
    return [
        value
        for sample_labels, value in families.get(name, [])
        if all(sample_labels.get(key) == expected for key, expected in labels.items())
    ]


def test_info_labels_and_sorted_model_join() -> None:
    families = _samples(render_run_metrics(_document()))
    assert (
        _one(
            families,
            "factory_run_info",
            **BASE,
            mode="scripted",
            status="completed",
            success="true",
            acceptance_status="accepted",
            physical_request_count_status="verified",
            factory_version="0.4.2",
        )
        == 1.0
    )


def test_info_uses_unknown_model_when_ids_empty() -> None:
    doc = _document()
    doc["model"]["ids"] = []
    families = _samples(render_run_metrics(doc))
    assert (
        _one(
            families,
            "factory_run_info",
            **{**BASE, "model": "unknown"},
            mode="scripted",
            status="completed",
            success="true",
            acceptance_status="accepted",
            physical_request_count_status="verified",
            factory_version="0.4.2",
        )
        == 1.0
    )


def test_wall_clock_omitted_when_null_and_partial_measurement() -> None:
    families = _samples(render_run_metrics(_document()))
    assert _one(families, "factory_run_wall_clock_seconds", **BASE, measurement="measured") == 12.5

    doc = _document()
    doc["wall_clock"] = _mv(4.0, "partial", "some_stage_durations_unavailable")
    families = _samples(render_run_metrics(doc))
    assert _one(families, "factory_run_wall_clock_seconds", **BASE, measurement="partial") == 4.0
    assert len(families["factory_run_wall_clock_seconds"]) == 1

    doc["wall_clock"] = _mv(None, "unavailable", "no_wall_clock")
    families = _samples(render_run_metrics(doc))
    assert "factory_run_wall_clock_seconds" not in families


def test_stage_times_and_parallel_overlap() -> None:
    families = _samples(render_run_metrics(_document()))
    assert (
        _one(
            families,
            "factory_run_stage_time_seconds",
            **BASE,
            stage="builder",
            kind="wall_clock",
            measurement="measured",
        )
        == 8.0
    )
    assert (
        _one(
            families,
            "factory_run_stage_time_seconds",
            **BASE,
            stage="builder",
            kind="model_api",
            measurement="partial",
        )
        == 3.5
    )
    assert (
        _one(
            families,
            "factory_run_stage_time_seconds",
            **BASE,
            stage="builder",
            kind="tool",
            measurement="measured",
        )
        == 1.0
    )
    assert (
        _one(
            families,
            "factory_run_stage_time_seconds",
            **BASE,
            stage="planner",
            kind="gate",
            measurement="measured",
        )
        == 0.25
    )
    assert not _matching(
        families,
        "factory_run_stage_time_seconds",
        **BASE,
        stage="builder",
        kind="gate",
    )
    assert (
        _one(
            families,
            "factory_run_parallel_overlap_seconds",
            **BASE,
            measurement="measured",
        )
        == 1.25
    )


def test_tokens_emit_separate_kinds_scopes_and_measurements() -> None:
    families = _samples(render_run_metrics(_document()))
    tokens = families["factory_run_tokens"]
    run_tokens = {
        labels["token_kind"]: (labels["measurement"], value)
        for labels, value in tokens
        if labels["scope"] == "run"
        and labels["stage"] == "all"
        and labels["run_id"] == RUN_ID
        and labels["model"] == "model-a+model-b"
        and labels["spec"] == "pingpong"
    }
    assert run_tokens == {
        "input": ("measured", 100.0),
        "output": ("measured", 20.0),
        "cached_input": ("partial", 40.0),
        "cache_write": ("measured", 5.0),
        "reasoning": ("estimated", 7.0),
    }
    assert "total_tokens" not in run_tokens
    assert all(labels["token_kind"] != "total_tokens" for labels, _ in tokens)
    assert (
        _one(
            families,
            "factory_run_tokens",
            **BASE,
            scope="stage",
            stage="builder",
            token_kind="input",
            measurement="measured",
        )
        == 80.0
    )
    assert (
        _one(
            families,
            "factory_run_tokens",
            **BASE,
            scope="stage",
            stage="builder",
            token_kind="cached_input",
            measurement="measured",
        )
        == 30.0
    )
    assert not _matching(
        families,
        "factory_run_tokens",
        **BASE,
        scope="stage",
        stage="builder",
        token_kind="reasoning",
    )
    assert not _matching(
        families,
        "factory_run_tokens",
        **BASE,
        scope="stage",
        stage="planner",
        token_kind="cached_input",
    )
    assert (
        _one(
            families,
            "factory_run_tokens",
            **BASE,
            scope="stage",
            stage="planner",
            token_kind="reasoning",
            measurement="measured",
        )
        == 1.0
    )


def test_requests_logical_calls_and_counters_include_zero() -> None:
    families = _samples(render_run_metrics(_document()))
    assert (
        _one(
            families,
            "factory_run_api_requests",
            **BASE,
            scope="run",
            stage="all",
            outcome="success",
        )
        == 3.0
    )
    assert (
        _one(
            families,
            "factory_run_api_requests",
            **BASE,
            scope="run",
            stage="all",
            outcome="unavailable",
        )
        == 1.0
    )
    assert (
        _one(
            families,
            "factory_run_api_requests",
            **BASE,
            scope="stage",
            stage="builder",
            outcome="success",
        )
        == 2.0
    )
    assert (
        _one(
            families,
            "factory_run_api_requests",
            **BASE,
            scope="stage",
            stage="planner",
            outcome="success",
        )
        == 1.0
    )
    assert (
        _one(
            families,
            "factory_run_logical_calls",
            **BASE,
            scope="run",
            stage="all",
        )
        == 4.0
    )
    assert (
        _one(
            families,
            "factory_run_logical_calls",
            **BASE,
            scope="stage",
            stage="builder",
        )
        == 2.0
    )
    assert _one(families, "factory_run_repairs", **BASE) == 0.0
    assert _one(families, "factory_run_schema_retries", **BASE) == 2.0
    assert _one(families, "factory_run_manual_interventions", **BASE) == 0.0


def test_gate_status_only_valid_gates_and_sanitized_status() -> None:
    doc = _document()
    doc["outcome"]["gates"] = {
        "G1": "pass",
        "G3": "fail",
        "G4": 'PASS / Weird!"',
        "G10": "pass",
        "G0": "pass",
        "extra": "pass",
    }
    families = _samples(render_run_metrics(doc))
    assert _one(families, "factory_run_gate_status", **BASE, gate="G1", status="pass") == 1.0
    assert _one(families, "factory_run_gate_status", **BASE, gate="G3", status="fail") == 1.0
    assert _one(families, "factory_run_gate_status", **BASE, gate="G4", status="pass_weird") == 1.0
    gates = {labels["gate"] for labels, _ in families["factory_run_gate_status"]}
    assert gates == {"G1", "G3", "G4"}


def test_caf_emitted_only_when_available_with_basis() -> None:
    families = _samples(render_run_metrics(_document()))
    assert _one(families, "factory_run_caf", **BASE, measurement="estimated", basis="caf") == 1.5
    assert (
        _one(families, "factory_run_caf", **BASE, measurement="estimated", basis="caf_proxy") == 2.5
    )

    doc = _document()
    doc["context"]["caf_proxy"] = _mv(None, "unavailable", "unique_context_unavailable")
    families = _samples(render_run_metrics(doc))
    assert {labels["basis"] for labels, _ in families["factory_run_caf"]} == {"caf"}

    doc["context"]["caf"] = _mv(None, "unavailable", "zero_denominator")
    families = _samples(render_run_metrics(doc))
    assert "factory_run_caf" not in families


def test_cost_omitted_when_null_and_zero_marginal_emitted() -> None:
    families = _samples(render_run_metrics(_document()))
    assert (
        _one(families, "factory_run_cost_usd", **BASE, stage="all", measurement="estimated")
        == 0.125
    )
    assert (
        _one(families, "factory_run_cost_usd", **BASE, stage="builder", measurement="estimated")
        == 0.1
    )

    doc = _document()
    doc["cost"] = {"accounted": _mv(None, "unavailable", "no_pricing_catalog")}
    doc["totals"]["cost"] = {"accounted": _mv(None, "unavailable", "no_pricing_catalog")}
    for stage in doc["stages"].values():
        stage["cost"] = {"accounted": _mv(None, "unavailable", "no_pricing_catalog")}
    families = _samples(render_run_metrics(doc))
    assert "factory_run_cost_usd" not in families

    doc = _document()
    doc["cost"] = {"accounted": _mv(0.0, "zero_marginal")}
    doc["totals"]["cost"] = {"accounted": _mv(0.0, "zero_marginal")}
    for stage in doc["stages"].values():
        stage["cost"] = {"accounted": _mv(0.0, "zero_marginal")}
    families = _samples(render_run_metrics(doc))
    assert (
        _one(families, "factory_run_cost_usd", **BASE, stage="all", measurement="zero_marginal")
        == 0.0
    )


def test_unsafe_labels_escaped_unknown_fields_ignored_and_nonfinite_skipped() -> None:
    doc = _document()
    doc["service_name"] = 'ping"pong\\spec\nline'
    doc["model"]["ids"] = ['model"b', "model-a", "model-a"]
    doc["extra_top_level"] = "UNDOCUMENTED-LEAK"
    doc["outcome"]["secret_detail"] = "OUTCOME-LEAK"
    doc["outcome"]["schema_retries"] = float("nan")
    doc["totals"]["usage"]["input_tokens"] = _mv(float("nan"))
    doc["wall_clock"] = _mv(float("inf"))
    doc["stages"]["builder"]["model_api_duration"] = _mv(float("-inf"))
    doc["cost"]["accounted"] = _mv(float("nan"))
    doc["stages"]["builder"]["cost"]["accounted"] = _mv(float("inf"))
    doc["context"]["caf"] = _mv(float("inf"))

    rendered = render_run_metrics(doc)
    assert "LEAK" not in rendered
    assert "TOP-SECRET-VALUE" not in rendered
    assert "do-not-leak-field" not in rendered
    assert "hidden-reviewer" not in rendered

    families = _samples(rendered)
    changed_base = {
        "run_id": RUN_ID,
        "model": 'model"b+model-a',
        "spec": 'ping"pong\\spec\nline',
    }
    assert (
        _one(
            families,
            "factory_run_info",
            **changed_base,
            mode="scripted",
            status="completed",
            success="true",
            acceptance_status="accepted",
            physical_request_count_status="verified",
            factory_version="0.4.2",
        )
        == 1.0
    )
    assert "factory_run_wall_clock_seconds" not in families
    assert "factory_run_schema_retries" not in families
    assert not _matching(
        families,
        "factory_run_stage_time_seconds",
        **changed_base,
        stage="builder",
        kind="model_api",
    )
    assert (
        _one(
            families,
            "factory_run_stage_time_seconds",
            **changed_base,
            stage="builder",
            kind="wall_clock",
            measurement="measured",
        )
        == 8.0
    )
    assert not _matching(
        families,
        "factory_run_tokens",
        **changed_base,
        scope="run",
        stage="all",
        token_kind="input",
    )
    assert not _matching(
        families,
        "factory_run_cost_usd",
        **changed_base,
        stage="all",
    )
    assert not _matching(families, "factory_run_cost_usd", **changed_base, stage="builder")
    assert _matching(families, "factory_run_cost_usd", **changed_base, stage="planner")
    assert not _matching(families, "factory_run_caf", **changed_base, basis="caf")
    assert _matching(families, "factory_run_caf", **changed_base, basis="caf_proxy")


def test_rendering_is_deterministic_and_typed_as_gauges() -> None:
    first = render_run_metrics(_document())
    second = render_run_metrics(_document())
    assert first == second
    assert first.endswith("\n")
    assert "# TYPE factory_run_info gauge" in first
    type_lines = [line for line in first.splitlines() if line.startswith("# TYPE ")]
    assert type_lines
    assert all(line.endswith(" gauge") for line in type_lines)
    metric_lines = [line for line in first.splitlines() if not line.startswith("#")]
    names = [line.split("{", 1)[0].split(" ", 1)[0] for line in metric_lines]
    assert names == sorted(names)


def test_render_rejects_invalid_run_id() -> None:
    doc = _document()
    doc["run_id"] = "../bad"
    with pytest.raises(ValueError):
        render_run_metrics(doc)


def _recording_transport(
    requests: list[httpx.Request], status_code: int = 202
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status_code)

    return httpx.MockTransport(handler)


def test_push_uses_put_grouping_path_body_and_content_type() -> None:
    assert PUSHGATEWAY_JOB == "factory-run"
    requests: list[httpx.Request] = []
    text = '# TYPE factory_run_info gauge\nfactory_run_info{run_id="x"} 1\n'
    with httpx.Client(transport=_recording_transport(requests)) as client:
        push_run_metrics("http://gateway.test:9091/", run_id=RUN_ID, text=text, client=client)
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "PUT"
    assert request.url.scheme == "http"
    assert request.url.host == "gateway.test"
    assert request.url.port == 9091
    assert request.url.path == f"/metrics/job/{PUSHGATEWAY_JOB}/run_id/{RUN_ID}"
    assert request.content.decode("utf-8") == text
    assert request.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"


@pytest.mark.parametrize(
    ("base_url", "expected_path"),
    [
        ("http://gateway.test:9091", f"/metrics/job/factory-run/run_id/{RUN_ID}"),
        ("http://gateway.test:9091/", f"/metrics/job/factory-run/run_id/{RUN_ID}"),
        ("https://gateway.test/prefix/", f"/prefix/metrics/job/factory-run/run_id/{RUN_ID}"),
    ],
)
def test_push_builds_url_for_base_variants(base_url: str, expected_path: str) -> None:
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests)) as client:
        push_run_metrics(base_url, run_id=RUN_ID, text="x 1\n", client=client)
    assert len(requests) == 1
    assert requests[0].url.path == expected_path


def test_push_accepts_maximum_length_run_id() -> None:
    run_id = "a" * 128
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests)) as client:
        push_run_metrics("http://gateway.test:9091", run_id=run_id, text="x 1\n", client=client)
    assert len(requests) == 1
    assert requests[0].url.path == f"/metrics/job/factory-run/run_id/{run_id}"


def test_delete_uses_delete_grouping_path() -> None:
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests, 202)) as client:
        delete_run_metrics("http://gateway.test:9091", run_id=RUN_ID, client=client)
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "DELETE"
    assert request.url.path == f"/metrics/job/factory-run/run_id/{RUN_ID}"
    assert request.content == b""


@pytest.mark.parametrize("status_code", [400, 404, 500])
def test_push_non_2xx_raises_sanitized_error(status_code: int) -> None:
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests, status_code)) as client:
        with pytest.raises(RunMetricsPushError) as exc_info:
            push_run_metrics(
                "http://secret-gateway.internal:9091",
                run_id=RUN_ID,
                text="x 1\n",
                client=client,
            )
    message = str(exc_info.value)
    assert "secret-gateway.internal" not in message
    assert "http://" not in message
    assert "9091" not in message
    assert str(status_code) in message


def test_delete_non_2xx_raises_sanitized_error() -> None:
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests, 503)) as client:
        with pytest.raises(RunMetricsPushError) as exc_info:
            delete_run_metrics(
                "http://secret-gateway.internal:9091",
                run_id=RUN_ID,
                client=client,
            )
    message = str(exc_info.value)
    assert "secret-gateway.internal" not in message
    assert "http://" not in message
    assert "9091" not in message


def test_transport_error_is_wrapped_without_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("failed http://secret-gateway.internal:9091", request=request)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        with pytest.raises(RunMetricsPushError) as exc_info:
            push_run_metrics(
                "http://secret-gateway.internal:9091",
                run_id=RUN_ID,
                text="x 1\n",
                client=client,
            )
    message = str(exc_info.value)
    assert "secret-gateway.internal" not in message
    assert "http://" not in message
    assert "ConnectError" in message


def test_owned_client_disables_trust_env_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, Any] = {}

    class FakeResponse:
        status_code = 202

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            calls["init"] = kwargs

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *exc: Any) -> None:
            calls["closed"] = True

        def put(self, url: str, **kwargs: Any) -> FakeResponse:
            calls["put"] = (url, kwargs)
            return FakeResponse()

    monkeypatch.setattr(run_export.httpx, "Client", FakeClient)
    push_run_metrics("http://gateway.test:9091/", run_id=RUN_ID, text="x 1\n", timeout_s=3.0)
    assert calls["init"]["trust_env"] is False
    assert calls["init"]["timeout"] == 3.0
    assert calls["closed"] is True
    url, kwargs = calls["put"]
    assert url == f"http://gateway.test:9091/metrics/job/factory-run/run_id/{RUN_ID}"
    assert kwargs["headers"]["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert kwargs["content"] == b"x 1\n"
    assert kwargs["timeout"] == 3.0


@pytest.mark.parametrize(
    "base_url",
    [
        "",
        "gateway:9091",
        "ftp://gateway.test:9091",
        "http://",
        "http://user:pass@gateway.test:9091",
        "http://gateway.test:9091?x=1",
        "http://gateway.test:9091#fragment",
        "http://gate way.test:9091",
        "http://gateway.test:notaport",
        "file:///tmp/pushgateway",
    ],
)
def test_invalid_base_url_raises_before_request(base_url: str) -> None:
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests)) as client:
        with pytest.raises(ValueError):
            push_run_metrics(base_url, run_id=RUN_ID, text="x 1\n", client=client)
        with pytest.raises(ValueError):
            delete_run_metrics(base_url, run_id=RUN_ID, client=client)
    assert requests == []


@pytest.mark.parametrize(
    "run_id",
    [
        "",
        "-leading",
        ".leading",
        "a/b",
        "../escape",
        "a b",
        "a\nb",
        "a" * 129,
        "é",
        "a?b",
        "a#b",
    ],
)
def test_invalid_run_id_raises_before_request(run_id: str) -> None:
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests)) as client:
        with pytest.raises(ValueError):
            push_run_metrics("http://gateway.test:9091", run_id=run_id, text="x 1\n", client=client)
        with pytest.raises(ValueError):
            delete_run_metrics("http://gateway.test:9091", run_id=run_id, client=client)
    assert requests == []
