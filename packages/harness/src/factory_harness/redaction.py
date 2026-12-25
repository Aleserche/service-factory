"""Redaction boundary and static sensitive-data scanning.

All persisted or externally visible text passes through this module so that
credentials, token-like values, URL userinfo, private IPv4 ranges and private
hostnames never reach artifacts, traces, metrics, evidence, or logs.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

REDACTED = "[REDACTED]"

_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_PRIVATE_IPV4 = (
    rf"(?<![\d.])(?:10\.{_OCTET}\.{_OCTET}\.{_OCTET}"
    rf"|172\.(?:1[6-9]|2[0-9]|3[01])\.{_OCTET}\.{_OCTET}"
    rf"|192\.168\.{_OCTET}\.{_OCTET})(?![\d.])"
)
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_PRIVATE_HOSTNAME = (
    rf"(?<![\w.-])(?:{_HOST_LABEL}\.)+(?:svc|local|internal)"
    rf"(?:\.{_HOST_LABEL})*(?![\w-])"
)

_SECRET_KEY = (
    r"password|passwd|pwd|secret|client[_-]?secret|token|access[_-]?token"
    r"|refresh[_-]?token|api[_-]?key|apikey|access[_-]?key|private[_-]?key"
)
_SENSITIVE_KEY_RE = re.compile(rf"(?i)^(?:.*[_-])?(?:{_SECRET_KEY}|credentials|authorization)$")


@dataclass(frozen=True)
class SensitiveFinding:
    """A redaction-boundary finding; never stores the matched sensitive text."""

    kind: Literal["secret", "private_address"]
    pattern: str
    start: int
    end: int
    line: int

    @property
    def code(self) -> str:
        return "secret_detected" if self.kind == "secret" else "private_address_detected"


@dataclass(frozen=True)
class _Rule:
    name: str
    kind: Literal["secret", "private_address"]
    regex: re.Pattern[str]
    replacement: str = REDACTED


_RULES: tuple[_Rule, ...] = (
    _Rule(
        name="authorization_header",
        kind="secret",
        regex=re.compile(
            r"(?i)\bAuthorization\s*[:=]\s*(?:Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]{6,}"
        ),
    ),
    _Rule(
        name="bearer_or_basic_token",
        kind="secret",
        regex=re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
    ),
    _Rule(
        name="url_userinfo",
        kind="secret",
        regex=re.compile(r"(?i)(?<=://)[^\s/:@]+:[^\s/@]+@"),
        replacement=f"{REDACTED}@",
    ),
    _Rule(
        name="secret_assignment",
        kind="secret",
        regex=re.compile(
            rf"(?i)['\"]?\b(?:{_SECRET_KEY})\b['\"]?[ \t]*[:=][ \t]*"
            r"(?!['\"]?\[REDACTED\])"
            r"(?:"
            r"'(?:[^'\\\r\n]|\\.)+'"
            r'|"(?:[^"\\\r\n]|\\.)+"'
            r"|[^\s\"'{}[\],;\r\n][^\r\n]*"
            r")"
        ),
    ),
    _Rule(
        name="token_prefix",
        kind="secret",
        regex=re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"
        ),
    ),
    _Rule(
        name="kubeconfig_material",
        kind="secret",
        regex=re.compile(
            r"(?i)\b(?:client-key-data|certificate-authority-data|client-certificate-data)"
            r"\s*:\s*[A-Za-z0-9+/=]{8,}"
        ),
    ),
    _Rule(
        name="private_ipv4",
        kind="private_address",
        regex=re.compile(_PRIVATE_IPV4),
    ),
    _Rule(
        name="private_hostname",
        kind="private_address",
        regex=re.compile(_PRIVATE_HOSTNAME, re.IGNORECASE),
    ),
)


def scan_sensitive_text(text: str) -> list[SensitiveFinding]:
    """Scans text for secret-like values and private addresses."""
    findings: list[SensitiveFinding] = []
    for rule in _RULES:
        for match in rule.regex.finditer(text):
            findings.append(
                SensitiveFinding(
                    kind=rule.kind,
                    pattern=rule.name,
                    start=match.start(),
                    end=match.end(),
                    line=text.count("\n", 0, match.start()) + 1,
                )
            )
    findings.sort(key=lambda finding: (finding.start, finding.end, finding.pattern))
    return findings


# Alias used by callers that prefer the "data" naming.
scan_sensitive_data = scan_sensitive_text


class Redactor:
    """Masks configured secret literals and secret-like/private-address patterns."""

    def __init__(self, secret_values: Iterable[str] | None = None) -> None:
        self._secret_values = sorted(
            {value for value in (secret_values or ()) if value},
            key=len,
            reverse=True,
        )

    def redact_text(self, text: str) -> str:
        if not text:
            return text
        result = text
        for secret in self._secret_values:
            result = result.replace(secret, REDACTED)
        for rule in _RULES:
            result = rule.regex.sub(rule.replacement, result)
        return result

    def redact_value(self, value: Any) -> Any:
        if isinstance(value, BaseModel):
            return self.redact_value(value.model_dump(mode="json"))
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, Mapping):
            redacted: dict[Any, Any] = {}
            for key, item in value.items():
                redacted_key = self.redact_text(key) if isinstance(key, str) else key
                if isinstance(key, str) and _SENSITIVE_KEY_RE.match(key):
                    redacted[redacted_key] = REDACTED
                else:
                    redacted[redacted_key] = self.redact_value(item)
            return redacted
        if isinstance(value, (list, tuple)):
            return [self.redact_value(item) for item in value]
        return value

    def scan(self, text: str) -> list[SensitiveFinding]:
        return scan_sensitive_text(text)
