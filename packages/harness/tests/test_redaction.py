from __future__ import annotations

from factory_harness.redaction import (
    REDACTED,
    Redactor,
    scan_sensitive_data,
    scan_sensitive_text,
)


def _codes(text: str) -> list[str]:
    return [finding.code for finding in scan_sensitive_text(text)]


def test_scan_detects_secrets() -> None:
    text = "\n".join(
        [
            "Authorization: Bearer abcdef1234567890",
            "password: hunter2value",
            '"api_key": "abcdef123456"',
            "postgres://user:pass@example.com/db",
            "token=ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        ]
    )
    findings = scan_sensitive_text(text)
    assert findings
    assert all(finding.kind == "secret" for finding in findings)
    assert all(finding.code == "secret_detected" for finding in findings)
    assert scan_sensitive_data(text) == findings
    assert {finding.line for finding in findings} == {1, 2, 3, 4, 5}


def test_scan_detects_private_addresses() -> None:
    text = "\n".join(
        [
            "host 10.1.2.3",
            "host 172.16.0.5",
            "host 172.31.255.255",
            "host 192.168.1.10",
            "kafka.lab.svc",
            "printer.local",
            "api.internal",
        ]
    )
    findings = scan_sensitive_text(text)
    assert [finding.kind for finding in findings] == ["private_address"] * 7
    assert all(finding.code == "private_address_detected" for finding in findings)


def test_scan_ignores_public_and_localhost_addresses() -> None:
    clean = "\n".join(
        [
            "8.8.8.8",
            "172.15.0.1",
            "172.32.0.1",
            "192.169.1.1",
            "localhost",
            "127.0.0.1",
            "example.com",
            "spec.yaml:service.name",
        ]
    )
    assert scan_sensitive_text(clean) == []


def test_finding_does_not_store_matched_secret() -> None:
    secret_literal = "hunter2value"
    findings = scan_sensitive_text(f"password: {secret_literal}")
    assert findings
    assert secret_literal not in repr(findings)


def test_redactor_masks_patterns_and_configured_values() -> None:
    redactor = Redactor(secret_values=["custom-super-secret"])
    text = "\n".join(
        [
            "custom-super-secret",
            "Authorization: Bearer abcdef1234567890",
            "password: hunter2value",
            "https://user:pass@example.com/path",
            "connect to 10.1.2.3 and 192.168.1.10",
            "hosts kafka.lab.svc and api.internal",
        ]
    )
    redacted = redactor.redact_text(text)
    for forbidden in [
        "custom-super-secret",
        "abcdef1234567890",
        "hunter2value",
        "user:pass",
        "10.1.2.3",
        "192.168.1.10",
        "kafka.lab.svc",
        "api.internal",
    ]:
        assert forbidden not in redacted
    assert REDACTED in redacted
    assert scan_sensitive_text(redacted) == []


def test_redact_value_walks_nested_structures_and_sensitive_keys() -> None:
    redactor = Redactor()
    value = {
        "message": "contact 10.0.0.8",
        "password": "hunter2value",
        "nested": {"api_key": "abcdef123456", "items": ["a", "db.internal"]},
        "tokens_in": 10,
        "count": 2,
    }
    redacted = redactor.redact_value(value)
    assert redacted["message"] == f"contact {REDACTED}"
    assert redacted["password"] == REDACTED
    assert redacted["nested"]["api_key"] == REDACTED
    assert redacted["nested"]["items"] == ["a", REDACTED]
    assert redacted["tokens_in"] == 10
    assert redacted["count"] == 2


def test_redactor_masks_quoted_multiword_password_completely() -> None:
    redactor = Redactor()
    text = 'password: "correct horse battery staple"'
    redacted = redactor.redact_text(text)
    assert redacted == REDACTED
    for word in ("correct", "horse", "battery", "staple", "password"):
        assert word not in redacted
    assert scan_sensitive_text(redacted) == []


def test_redactor_masks_unquoted_multiword_secret() -> None:
    redactor = Redactor()
    text = "api_key=correct horse battery staple"
    redacted = redactor.redact_text(text)
    assert redacted == REDACTED
    for word in ("correct", "horse", "battery", "staple", "api_key"):
        assert word not in redacted
    assert scan_sensitive_text(redacted) == []


def test_schema_property_names_are_not_flagged_as_secrets() -> None:
    text = "\n".join(
        [
            "properties:",
            "  token:",
            "    type: string",
            "  password:",
            "    type: string",
            "  api_key:",
            "    type: string",
            "flow: { token: { type: string }, password: { type: string } }",
        ]
    )
    assert scan_sensitive_text(text) == []
    redactor = Redactor()
    assert redactor.redact_text(text) == text
