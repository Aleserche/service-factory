"""Read-only Argo CD API client using only GET application endpoints."""

from __future__ import annotations

from typing import Any

import httpx


class ArgoClientError(RuntimeError):
    """Raised when the read-only Argo CD API request fails."""


class ArgoCdApiClient:
    """Read-only Argo CD HTTP API client with optional bearer token auth."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str | None = None,
        verify_tls: bool = True,
        timeout_s: float = 10.0,
    ) -> None:
        headers: dict[str, str] = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers=headers,
            verify=verify_tls,
            trust_env=False,
            timeout=timeout_s,
        )

    def get_application(self, name: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        """Reads one Argo CD Application; never calls a mutating endpoint."""

        try:
            response = self._client.get(
                f"/api/v1/applications/{name}",
                timeout=timeout_s if timeout_s is not None else 10.0,
            )
        except httpx.HTTPError as exc:
            raise ArgoClientError(f"argocd read failed: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise ArgoClientError(f"argocd read failed with HTTP {response.status_code}")
        try:
            document = response.json()
        except ValueError as exc:
            raise ArgoClientError("argocd read returned invalid JSON") from exc
        if not isinstance(document, dict):
            raise ArgoClientError("argocd read returned non-object JSON")
        return document

    def close(self) -> None:
        """Closes the underlying HTTP client."""

        self._client.close()


__all__ = ["ArgoCdApiClient", "ArgoClientError"]
