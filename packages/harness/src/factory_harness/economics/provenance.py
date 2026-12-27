"""Safe provenance identifiers for exported economic artifacts."""

from __future__ import annotations

import re
from typing import Any

SAFE_REFERENCE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
REDACTED_REFERENCE = "redacted_reference"


def safe_reference(value: Any) -> str | None:
    """Returns a bounded identifier or a non-sensitive replacement token."""
    if value is None:
        return None
    if isinstance(value, str) and SAFE_REFERENCE_PATTERN.fullmatch(value):
        return value
    return REDACTED_REFERENCE


__all__ = ["REDACTED_REFERENCE", "SAFE_REFERENCE_PATTERN", "safe_reference"]
