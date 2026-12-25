from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest
from factory_harness.model import (
    ModelAdapterError,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ScriptedAdapter,
    ScriptedFixtureMissing,
)


def _request(
    call_index: int = 1, scenario: str = "default", stage: str = "spec_gate"
) -> ModelRequest:
    return ModelRequest(
        messages=[ModelMessage(role="user", content="prompt")],
        metadata={
            "run_id": "run-1",
            "stage": stage,
            "attempt": 1,
            "model_call_index": call_index,
            "scenario": scenario,
        },
    )


def _write_fixture(
    fixtures_dir: Path,
    scenario: str,
    stage: str,
    call_index: int,
    payload: dict[str, object],
) -> Path:
    path = fixtures_dir / scenario / stage / f"{call_index}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_scripted_adapter_reads_fixture_and_validates_response(tmp_path: Path) -> None:
    fixtures_dir = tmp_path / "fixtures"
    _write_fixture(
        fixtures_dir,
        "default",
        "spec_gate",
        1,
        {
            "content": '{"findings": []}',
            "structured": {"findings": []},
            "tool_calls": [],
            "tokens_in": 10,
            "tokens_out": 2,
            "finish_reason": "stop",
        },
    )
    adapter = ScriptedAdapter(fixtures_dir)
    response = adapter.complete(_request(call_index=1))
    assert isinstance(response, ModelResponse)
    assert response.content == '{"findings": []}'
    assert response.structured == {"findings": []}
    assert response.tool_calls == []
    assert response.tokens_in == 10
    assert response.tokens_out == 2
    assert response.finish_reason == "stop"


def test_scripted_adapter_defaults_for_minimal_fixture(tmp_path: Path) -> None:
    fixtures_dir = tmp_path / "fixtures"
    _write_fixture(fixtures_dir, "scenario-a", "planner", 2, {"structured": {"ok": True}})
    adapter = ScriptedAdapter(fixtures_dir)
    response = adapter.complete(_request(call_index=2, scenario="scenario-a", stage="planner"))
    assert response.structured == {"ok": True}
    assert response.content is None
    assert response.tokens_in == 0
    assert response.tokens_out == 0
    assert response.finish_reason == "stop"


def test_scripted_adapter_missing_fixture_is_deterministic(tmp_path: Path) -> None:
    adapter = ScriptedAdapter(tmp_path / "fixtures")
    with pytest.raises(ScriptedFixtureMissing) as first:
        adapter.complete(_request(call_index=7))
    with pytest.raises(ScriptedFixtureMissing) as second:
        adapter.complete(_request(call_index=7))
    assert str(first.value) == str(second.value)
    assert "default/spec_gate/7.json" in str(first.value)
    assert str(tmp_path) not in str(first.value)


def test_scripted_adapter_missing_metadata_raises_fixture_missing(tmp_path: Path) -> None:
    adapter = ScriptedAdapter(tmp_path / "fixtures")
    request = ModelRequest(messages=[ModelMessage(role="user", content="prompt")], metadata={})
    with pytest.raises(ScriptedFixtureMissing):
        adapter.complete(request)


def test_scripted_adapter_invalid_fixture_raises_adapter_error(tmp_path: Path) -> None:
    fixtures_dir = tmp_path / "fixtures"
    path = fixtures_dir / "default" / "spec_gate" / "1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    adapter = ScriptedAdapter(fixtures_dir)
    with pytest.raises(ModelAdapterError) as exc:
        adapter.complete(_request(call_index=1))
    assert not isinstance(exc.value, ScriptedFixtureMissing)
    assert "default/spec_gate/1.json" in str(exc.value)


def test_scripted_adapter_malformed_fixture_payload_raises_adapter_error(tmp_path: Path) -> None:
    fixtures_dir = tmp_path / "fixtures"
    _write_fixture(fixtures_dir, "default", "spec_gate", 1, {"tokens_in": "not-an-int"})
    adapter = ScriptedAdapter(fixtures_dir)
    with pytest.raises(ModelAdapterError):
        adapter.complete(_request(call_index=1))


def test_scripted_adapter_never_opens_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixtures_dir = tmp_path / "fixtures"
    _write_fixture(fixtures_dir, "default", "spec_gate", 1, {"structured": {"findings": []}})

    def _blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)

    response = ScriptedAdapter(fixtures_dir).complete(_request(call_index=1))
    assert response.structured == {"findings": []}
