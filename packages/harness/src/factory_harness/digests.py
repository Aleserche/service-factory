"""Canonical JSON serialization and SHA-256 digest helpers."""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Any

from pydantic import BaseModel


def _to_jsonable(value: Any) -> Any:
    """Convert Pydantic models and nested containers into JSON-compatible values."""
    if isinstance(value, BaseModel):
        return _to_jsonable(value.model_dump(mode="json"))
    if isinstance(value, Enum):
        return _to_jsonable(value.value)
    if isinstance(value, dict):
        return {
            key if isinstance(key, str) else str(key): _to_jsonable(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"Value of type {type(value).__name__} is not JSON serializable")


def canonical_json(value: Any) -> str:
    """Serializes a value as sorted-key, compact, UTF-8 JSON (no NaN)."""
    return json.dumps(
        _to_jsonable(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_bytes(data: bytes) -> str:
    """Returns the prefixed SHA-256 digest of raw bytes."""
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def canonical_sha256(value: Any) -> str:
    """Returns the prefixed SHA-256 digest of the canonical JSON form of value."""
    return sha256_bytes(canonical_json(value).encode("utf-8"))
