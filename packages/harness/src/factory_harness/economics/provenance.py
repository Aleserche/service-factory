"""Safe provenance identifiers for exported economic artifacts."""

from __future__ import annotations

import hashlib
import re
from typing import Any

SAFE_REFERENCE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
REDACTED_REFERENCE = "redacted_reference"


def safe_reference(value: Any) -> str | None:
    """Returns a bounded identifier or a deterministic non-sensitive pseudonym.

    Distinct unsafe values receive distinct pseudonyms so exporting sanitized reports
    never merges separate accounting groups (models, providers, currencies, quota units).
    """
    if value is None:
        return None
    if (
        isinstance(value, str)
        and SAFE_REFERENCE_PATTERN.fullmatch(value)
        and value != REDACTED_REFERENCE
        and not value.startswith(f"{REDACTED_REFERENCE}_")
    ):
        return value
    digest = hashlib.sha256(str(value).encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"{REDACTED_REFERENCE}_{digest}"


__all__ = ["REDACTED_REFERENCE", "SAFE_REFERENCE_PATTERN", "safe_reference"]
