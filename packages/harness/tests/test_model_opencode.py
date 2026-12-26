from __future__ import annotations

import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
from factory_harness.model import (
    OPENCODE_DEFAULT_BASE_URL,
    ModelMessage,
    ModelRequest,
    ModelUnavailableError,
    OpenAICompatibleAdapter,
    OpenCodeAdapter,
)
from factory_harness.version import FACTORY_VERSION


@contextmanager
def _stub_server(
    body: Any,
    *,
    status: int = 200,
    raw_body: bytes | None = None,
) -> Generator[tuple[str, list[dict[str, Any]]]]:
    captured: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            captured.append(
                {
                    "path": self.path,
                    "headers": {key.lower(): value for key, value in self.headers.items()},
                    "body": parsed,
                }
            )
            payload = raw_body if raw_body is not None else json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = server.server_address
        host, port = str(address[0]), int(address[1])
        yield f"http://{host}:{port}/v1/", captured
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _body() -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps({"findings": []}),
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": "{}"},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 13, "completion_tokens": 7},
    }


def _request(**overrides: Any) -> ModelRequest:
    defaults: dict[str, Any] = {
        "messages": [
            ModelMessage(role="system", content="system prompt"),
            ModelMessage(role="user", content="user data"),
        ],
        "response_schema": {"type": "object", "properties": {"findings": {"type": "array"}}},
        "tool_schemas": [{"type": "function", "function": {"name": "read_file"}}],
        "max_output_tokens": 64,
        "metadata": {"run_id": "run-alpha"},
    }
    defaults.update(overrides)
    return ModelRequest(**defaults)


def test_opencode_default_base_url_and_request_headers_and_parse() -> None:
    with _stub_server(_body()) as (base_url, captured):
        adapter = OpenCodeAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key="opencode-secret-key",
        )
        response = adapter.complete(_request())

    default_adapter = OpenCodeAdapter(model="configured-alias", api_key="unused")
    assert default_adapter.base_url == OPENCODE_DEFAULT_BASE_URL
    assert OPENCODE_DEFAULT_BASE_URL == "https://opencode.ai/inference/go/openai/v1"

    sent = captured[0]
    assert sent["path"] == "/v1/chat/completions"
    assert sent["headers"]["authorization"] == "Bearer opencode-secret-key"
    assert sent["headers"]["content-type"] == "application/json"
    assert sent["headers"]["user-agent"] == f"service-factory/{FACTORY_VERSION}"
    assert sent["headers"]["x-opencode-session"].startswith("ses_")
    assert sent["body"]["model"] == "configured-alias"
    assert sent["body"]["messages"] == [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "user data"},
    ]
    assert sent["body"]["max_tokens"] == 64
    assert sent["body"]["tools"] == [{"type": "function", "function": {"name": "read_file"}}]
    assert sent["body"]["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "response",
            "schema": {"type": "object", "properties": {"findings": {"type": "array"}}},
        },
    }
    assert response.content == json.dumps({"findings": []})
    assert response.structured == {"findings": []}
    assert response.tokens_in == 13
    assert response.tokens_out == 7
    assert response.finish_reason == "tool_calls"


def test_opencode_session_header_is_deterministic_per_run_id() -> None:
    with _stub_server(_body()) as (base_url, captured):
        adapter = OpenCodeAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key="opencode-secret-key",
        )
        adapter.complete(_request(metadata={"run_id": "run-alpha"}))
        adapter.complete(_request(metadata={"run_id": "run-alpha", "attempt": 2}))
        adapter.complete(_request(metadata={"run_id": "run-beta"}))
        no_run_first = OpenCodeAdapter(
            base_url=base_url, model="configured-alias", api_key="opencode-secret-key"
        )
        no_run_first.complete(_request(metadata={}))
        no_run_first.complete(_request(metadata={"stage": "planner"}))
        override = OpenCodeAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key="opencode-secret-key",
            session_id="ses_explicit",
        )
        override.complete(_request(metadata={"run_id": "run-alpha"}))

    sessions = [call["headers"]["x-opencode-session"] for call in captured]
    assert sessions[0] == sessions[1]
    assert sessions[0] != sessions[2]
    assert sessions[3] == sessions[4]
    assert sessions[5] == "ses_explicit"
    assert all(session for session in sessions)


def test_opencode_strips_leading_model_prefix_only() -> None:
    with _stub_server(_body()) as (base_url, captured):
        adapter = OpenCodeAdapter(
            base_url=base_url,
            model="opencode-go/fallback-model",
            api_key="opencode-secret-key",
        )
        adapter.complete(_request(model="opencode-go/deepseek-v4.1-flash"))
        adapter.complete(_request(model="vendor/model"))
        adapter.complete(_request(model=""))

    assert [call["body"]["model"] for call in captured] == [
        "deepseek-v4.1-flash",
        "vendor/model",
        "fallback-model",
    ]


def test_opencode_errors_map_without_key_or_prompt_leakage() -> None:
    api_key = "opencode-super-secret-value"
    with _stub_server({"error": "rate limited"}, status=429) as (base_url, _captured):
        adapter = OpenCodeAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key=api_key,
        )
        with pytest.raises(ModelUnavailableError) as exc:
            adapter.complete(_request())

    message = str(exc.value)
    assert "429" in message
    assert api_key not in message
    assert "user data" not in message

    with _stub_server({}, raw_body=b"not-json") as (base_url, _captured):
        adapter = OpenCodeAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key=api_key,
        )
        with pytest.raises(ModelUnavailableError):
            adapter.complete(_request())

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        adapter = OpenCodeAdapter(
            base_url="http://stub.invalid/v1",
            model="configured-alias",
            api_key=api_key,
            client=client,
        )
        with pytest.raises(ModelUnavailableError) as transport_exc:
            adapter.complete(_request())
    finally:
        client.close()
    assert api_key not in str(transport_exc.value)


def test_openai_compatible_adapter_accepts_optional_headers_and_user_agent() -> None:
    with _stub_server(_body()) as (base_url, captured):
        adapter = OpenAICompatibleAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key="dummy-key",
            headers={"X-Custom": "value"},
            user_agent="service-factory/test",
        )
        adapter.complete(_request())

    sent = captured[0]
    assert sent["headers"]["authorization"] == "Bearer dummy-key"
    assert sent["headers"]["x-custom"] == "value"
    assert sent["headers"]["user-agent"] == "service-factory/test"
