from __future__ import annotations

import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

import httpx
import pytest
from factory_harness.model import (
    ModelMessage,
    ModelRequest,
    ModelUnavailableError,
    OpenAICompatibleAdapter,
)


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


def _request(**overrides: Any) -> ModelRequest:
    defaults: dict[str, Any] = {
        "messages": [
            ModelMessage(role="system", content="system prompt"),
            ModelMessage(role="user", content="user data"),
        ],
        "response_schema": {"type": "object", "properties": {"findings": {"type": "array"}}},
        "tool_schemas": [{"type": "function", "function": {"name": "read_file"}}],
        "max_output_tokens": 64,
        "timeout_s": 12.5,
    }
    defaults.update(overrides)
    return ModelRequest(**defaults)


def test_openai_compatible_request_path_headers_payload_and_parse() -> None:
    body = {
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
        "usage": {"prompt_tokens": 11, "completion_tokens": 3},
    }
    with _stub_server(body) as (base_url, captured):
        adapter = OpenAICompatibleAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key="dummy-api-key",
        )
        response = adapter.complete(_request())

    assert len(captured) == 1
    sent = captured[0]
    assert sent["path"] == "/v1/chat/completions"
    assert sent["headers"]["authorization"] == "Bearer dummy-api-key"
    assert "application/json" in sent["headers"]["content-type"]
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
    assert response.tool_calls == [
        {
            "id": "call-1",
            "type": "function",
            "function": {"name": "read_file", "arguments": "{}"},
        }
    ]
    assert response.tokens_in == 11
    assert response.tokens_out == 3
    assert response.finish_reason == "tool_calls"


def test_openai_compatible_forwards_tool_history_messages() -> None:
    body = {
        "choices": [
            {
                "message": {"role": "assistant", "content": "done"},
                "finish_reason": "stop",
            }
        ]
    }
    assistant_tool_call = {
        "id": "call-1",
        "type": "function",
        "function": {"name": "read_file", "arguments": '{"path":"README.md"}'},
    }
    request = _request(
        response_schema=None,
        tool_schemas=[{"type": "function", "function": {"name": "read_file"}}],
        messages=[
            ModelMessage(role="system", content="policy"),
            ModelMessage(role="user", content="task"),
            ModelMessage(
                role="assistant",
                content="",
                tool_calls=[assistant_tool_call],
            ),
            ModelMessage(
                role="tool",
                content='{"content":"# Protected"}',
                tool_call_id="call-1",
                name="read_file",
            ),
        ],
    )
    with _stub_server(body) as (base_url, captured):
        adapter = OpenAICompatibleAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key="",
        )
        adapter.complete(request)
    sent_messages = captured[0]["body"]["messages"]
    assert sent_messages[0] == {"role": "system", "content": "policy"}
    assert sent_messages[2] == {
        "role": "assistant",
        "content": "",
        "tool_calls": [assistant_tool_call],
    }
    assert sent_messages[3] == {
        "role": "tool",
        "content": '{"content":"# Protected"}',
        "tool_call_id": "call-1",
        "name": "read_file",
    }
    assert "tool_call_id" not in sent_messages[1]
    assert "tool_calls" not in sent_messages[1]


def test_openai_compatible_request_model_override_optional_fields_and_no_key() -> None:
    body = {
        "choices": [
            {
                "message": {"role": "assistant", "content": "plain text"},
                "finish_reason": "stop",
            }
        ]
    }
    with _stub_server(body) as (base_url, captured):
        adapter = OpenAICompatibleAdapter(
            base_url=base_url + "/",
            model="configured-alias",
            api_key="",
        )
        response = adapter.complete(
            _request(
                model="request-alias",
                response_schema=None,
                tool_schemas=None,
                max_output_tokens=None,
            )
        )

    sent = captured[0]
    assert sent["path"] == "/v1/chat/completions"
    assert "authorization" not in sent["headers"]
    assert sent["body"]["model"] == "request-alias"
    assert "max_tokens" not in sent["body"]
    assert "tools" not in sent["body"]
    assert "response_format" not in sent["body"]
    assert response.content == "plain text"
    assert response.structured is None
    assert response.tool_calls == []
    assert response.tokens_in == 0
    assert response.tokens_out == 0
    assert response.finish_reason == "stop"


def test_openai_compatible_non_json_content_leaves_structured_none() -> None:
    body = {
        "choices": [
            {
                "message": {"role": "assistant", "content": "not-json"},
                "finish_reason": "stop",
            }
        ]
    }
    with _stub_server(body) as (base_url, _captured):
        adapter = OpenAICompatibleAdapter(
            base_url=base_url, model="configured-alias", api_key="dummy-key"
        )
        response = adapter.complete(_request())

    assert response.content == "not-json"
    assert response.structured is None


def test_openai_compatible_http_error_raises_model_unavailable_without_leaking_key() -> None:
    with _stub_server({"error": "boom"}, status=503) as (base_url, _captured):
        adapter = OpenAICompatibleAdapter(
            base_url=base_url,
            model="configured-alias",
            api_key="super-secret-api-key",
        )
        with pytest.raises(ModelUnavailableError) as exc:
            adapter.complete(_request())

    message = str(exc.value)
    assert "503" in message
    assert "super-secret-api-key" not in message
    assert "user data" not in message


def test_openai_compatible_transport_error_raises_model_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        adapter = OpenAICompatibleAdapter(
            base_url="http://stub.invalid/v1",
            model="configured-alias",
            api_key="super-secret-api-key",
            client=client,
        )
        with pytest.raises(ModelUnavailableError) as exc:
            adapter.complete(_request())
    finally:
        client.close()

    assert "super-secret-api-key" not in str(exc.value)


def test_openai_compatible_invalid_json_or_missing_choices_raises_model_unavailable() -> None:
    with _stub_server({}, raw_body=b"not-json") as (base_url, _captured):
        adapter = OpenAICompatibleAdapter(
            base_url=base_url, model="configured-alias", api_key="dummy-key"
        )
        with pytest.raises(ModelUnavailableError):
            adapter.complete(_request())

    with _stub_server({"choices": []}) as (base_url, _captured):
        adapter = OpenAICompatibleAdapter(
            base_url=base_url, model="configured-alias", api_key="dummy-key"
        )
        with pytest.raises(ModelUnavailableError):
            adapter.complete(_request())


def test_openai_compatible_passes_request_timeout_to_client() -> None:
    captured: dict[str, Any] = {}

    class _FakeClient:
        def post(
            self,
            url: str,
            *,
            json: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None,
            timeout: float | None = None,
        ) -> httpx.Response:
            captured.update({"url": url, "json": json, "headers": headers, "timeout": timeout})
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": '{"findings": []}'},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )

    adapter = OpenAICompatibleAdapter(
        base_url="http://stub.invalid/v1/",
        model="configured-alias",
        api_key="dummy-key",
        client=cast(httpx.Client, _FakeClient()),
    )
    response = adapter.complete(_request(timeout_s=4.25))

    assert captured["url"] == "http://stub.invalid/v1/chat/completions"
    assert captured["timeout"] == 4.25
    assert response.structured == {"findings": []}


def test_openai_compatible_type_error_is_not_retried_without_timeout() -> None:
    seen_timeouts: list[float | None] = []

    class _RejectingClient:
        def post(
            self,
            url: str,
            *,
            json: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None,
            timeout: float | None = None,
        ) -> httpx.Response:
            seen_timeouts.append(timeout)
            raise TypeError("unexpected keyword argument 'timeout'")

    adapter = OpenAICompatibleAdapter(
        base_url="http://stub.invalid/v1/",
        model="configured-alias",
        api_key="dummy-key",
        client=cast(httpx.Client, _RejectingClient()),
    )
    with pytest.raises(TypeError, match="timeout"):
        adapter.complete(_request(timeout_s=4.25))

    assert seen_timeouts == [4.25]
