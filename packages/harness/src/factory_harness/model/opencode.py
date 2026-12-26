"""OpenCode Go adapter built on the OpenAI-compatible chat-completions transport."""

from __future__ import annotations

import hashlib
import secrets

import httpx

from factory_harness.model.openai_compatible import OpenAICompatibleAdapter
from factory_harness.model.protocol import ModelRequest
from factory_harness.version import FACTORY_VERSION

OPENCODE_DEFAULT_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
OPENCODE_MODEL_PREFIX = "opencode-go/"
OPENCODE_SESSION_HEADER = "x-opencode-session"


class OpenCodeAdapter(OpenAICompatibleAdapter):
    """Calls the OpenCode Go endpoint with Go-required client headers and session affinity."""

    def __init__(
        self,
        base_url: str = OPENCODE_DEFAULT_BASE_URL,
        model: str = "",
        api_key: str = "",
        client: httpx.Client | None = None,
        *,
        session_id: str | None = None,
        user_agent: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(
            base_url=base_url,
            model=model,
            api_key=api_key,
            client=client,
            headers=headers,
            user_agent=user_agent or f"service-factory/{FACTORY_VERSION}",
        )
        self._explicit_session_id = session_id
        self._default_session_id = session_id or f"ses_{secrets.token_hex(16)}"

    def _resolve_model(self, request: ModelRequest) -> str:
        return super()._resolve_model(request).removeprefix(OPENCODE_MODEL_PREFIX)

    def _session_id(self, request: ModelRequest | None) -> str:
        if self._explicit_session_id is not None:
            return self._explicit_session_id
        run_id = request.metadata.get("run_id") if request is not None else None
        if isinstance(run_id, str) and run_id:
            digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32]
            return f"ses_{digest}"
        return self._default_session_id

    def _headers(self, request: ModelRequest | None = None) -> dict[str, str]:
        headers = super()._headers(request)
        headers[OPENCODE_SESSION_HEADER] = self._session_id(request)
        return headers


__all__ = [
    "OPENCODE_DEFAULT_BASE_URL",
    "OPENCODE_MODEL_PREFIX",
    "OPENCODE_SESSION_HEADER",
    "OpenCodeAdapter",
]
