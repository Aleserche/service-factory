"""OpenAI-compatible chat-completions adapter over httpx."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import httpx

from factory_harness.model.protocol import (
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
)
from factory_harness.model.usage import parse_openai_chat_usage


class OpenAICompatibleAdapter:
    """Calls an OpenAI-compatible chat-completions endpoint configured from config/env."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        client: httpx.Client | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        user_agent: str | None = None,
    ) -> None:
        self.base_url = base_url
        self.model = model
        self.api_key = api_key
        self._client = client
        self._extra_headers = dict(headers or {})
        self._user_agent = user_agent

    def _headers(self, request: ModelRequest | None = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self._user_agent:
            headers["User-Agent"] = self._user_agent
        headers.update(self._extra_headers)
        return headers

    def _resolve_model(self, request: ModelRequest) -> str:
        return request.model or self.model

    def resolved_model_id(self, request: ModelRequest) -> str:
        """Returns the upstream model id sent to the provider."""
        return self._resolve_model(request)

    def _payload(self, request: ModelRequest) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        for message in request.messages:
            item: dict[str, Any] = {"role": message.role, "content": message.content}
            if message.tool_call_id is not None:
                item["tool_call_id"] = message.tool_call_id
            if message.name is not None:
                item["name"] = message.name
            if message.tool_calls is not None:
                item["tool_calls"] = message.tool_calls
            messages.append(item)
        payload: dict[str, Any] = {
            "model": self._resolve_model(request),
            "messages": messages,
        }
        if request.max_output_tokens is not None:
            payload["max_tokens"] = request.max_output_tokens
        if request.tool_schemas:
            payload["tools"] = request.tool_schemas
        if request.response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "schema": request.response_schema},
            }
        return payload

    def complete(self, request: ModelRequest) -> ModelResponse:
        url = f"{self.base_url.rstrip('/')}/chat/completions"
        payload = self._payload(request)
        headers = self._headers(request)

        try:
            if self._client is not None:
                response = self._post(self._client, url, payload, headers, request.timeout_s)
            else:
                with httpx.Client() as client:
                    response = self._post(client, url, payload, headers, request.timeout_s)
        except httpx.HTTPError as exc:
            raise ModelUnavailableError(f"model transport error: {type(exc).__name__}") from exc

        if response.status_code >= 400:
            preserved_usage = None
            try:
                error_body = response.json()
                if isinstance(error_body, dict):
                    parsed_usage = parse_openai_chat_usage(error_body.get("usage"))
                    if parsed_usage.source != "unavailable":
                        preserved_usage = parsed_usage
            except ValueError:
                pass
            raise ModelUnavailableError(
                f"model endpoint returned HTTP {response.status_code}", usage=preserved_usage
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise ModelUnavailableError("model endpoint returned invalid JSON") from exc

        return self._parse_body(body, request)

    @staticmethod
    def _post(
        client: httpx.Client,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        timeout_s: float,
    ) -> httpx.Response:
        return client.post(url, json=payload, headers=headers, timeout=timeout_s)

    @staticmethod
    def _parse_body(body: Any, request: ModelRequest) -> ModelResponse:
        if not isinstance(body, dict):
            raise ModelUnavailableError("model response body is invalid")
        raw_usage = body.get("usage")
        if raw_usage is not None and not isinstance(raw_usage, dict):
            raise ModelUnavailableError("model response usage is invalid")
        usage = parse_openai_chat_usage(raw_usage)
        preserved_usage = usage if usage.source != "unavailable" else None

        def invalid(message: str) -> ModelUnavailableError:
            return ModelUnavailableError(message, usage=preserved_usage)

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise invalid("model response has no choices")
        choice = choices[0]
        if not isinstance(choice, dict):
            raise invalid("model response choice is invalid")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise invalid("model response message is invalid")

        content = message.get("content")
        if content is not None and not isinstance(content, str):
            raise invalid("model response content is invalid")
        raw_tool_calls = message.get("tool_calls") or []
        if not isinstance(raw_tool_calls, list) or any(
            not isinstance(tool_call, dict) for tool_call in raw_tool_calls
        ):
            raise invalid("model response tool_calls is invalid")
        tool_calls: list[dict[str, Any]] = list(raw_tool_calls)

        tokens_in = usage.input_tokens or 0
        tokens_out = usage.output_tokens or 0

        finish_reason = choice.get("finish_reason")
        if finish_reason is None:
            finish_reason = "stop"
        if not isinstance(finish_reason, str):
            raise invalid("model response finish_reason is invalid")

        structured: Any | None = None
        if request.response_schema is not None and isinstance(content, str):
            try:
                parsed = json.loads(content)
            except json.JSONDecodeError, ValueError:
                parsed = None
            if isinstance(parsed, dict):
                structured = parsed

        return ModelResponse(
            content=content,
            structured=structured,
            tool_calls=tool_calls,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            finish_reason=finish_reason,
            usage=usage,
        )


__all__ = ["OpenAICompatibleAdapter"]
