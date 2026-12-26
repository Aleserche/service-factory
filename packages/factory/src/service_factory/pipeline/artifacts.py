"""Stage artifact type identifiers and response schemas."""

from __future__ import annotations

from typing import Any

ARTIFACT_VALIDATION_VERDICT = "validation_verdict"
ARTIFACT_NORMALIZED_SPEC = "normalized_spec"
ARTIFACT_PLAN = "plan"
ARTIFACT_DOD_PREVIEW = "dod_preview"
ARTIFACT_APPROVAL_RECORD = "approval_record"
ARTIFACT_BUILD_MANIFEST = "build_manifest"
ARTIFACT_VERIFICATION_REPORT = "verification_report"
ARTIFACT_RELEASE_EVIDENCE = "release_evidence"
ARTIFACT_RUN_REPORT = "run_report"
ARTIFACT_RUN_REPORT_MARKDOWN = "run_report_markdown"

SEMANTIC_FINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["code", "rule_id", "location", "message"],
    "additionalProperties": False,
    "properties": {
        "code": {
            "type": "string",
            "enum": [
                "semantic_contradiction",
                "semantic_incomplete",
                "semantic_unsupported_feature",
            ],
        },
        "rule_id": {"type": "string", "minLength": 1},
        "location": {"type": "string", "minLength": 1},
        "message": {"type": "string", "minLength": 1},
        "severity": {"type": "string", "enum": ["error", "warning"], "default": "error"},
        "feature": {"type": "string", "minLength": 1},
    },
}

SEMANTIC_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["findings"],
    "additionalProperties": False,
    "properties": {
        "findings": {
            "type": "array",
            "items": SEMANTIC_FINDING_SCHEMA,
        }
    },
}

ARTIFACT_TYPES: tuple[str, ...] = (
    ARTIFACT_VALIDATION_VERDICT,
    ARTIFACT_NORMALIZED_SPEC,
    ARTIFACT_PLAN,
    ARTIFACT_DOD_PREVIEW,
    ARTIFACT_APPROVAL_RECORD,
    ARTIFACT_BUILD_MANIFEST,
    ARTIFACT_VERIFICATION_REPORT,
    ARTIFACT_RELEASE_EVIDENCE,
    ARTIFACT_RUN_REPORT,
    ARTIFACT_RUN_REPORT_MARKDOWN,
)

__all__ = [
    "ARTIFACT_APPROVAL_RECORD",
    "ARTIFACT_BUILD_MANIFEST",
    "ARTIFACT_DOD_PREVIEW",
    "ARTIFACT_NORMALIZED_SPEC",
    "ARTIFACT_PLAN",
    "ARTIFACT_RELEASE_EVIDENCE",
    "ARTIFACT_RUN_REPORT",
    "ARTIFACT_RUN_REPORT_MARKDOWN",
    "ARTIFACT_TYPES",
    "ARTIFACT_VALIDATION_VERDICT",
    "ARTIFACT_VERIFICATION_REPORT",
    "SEMANTIC_FINDING_SCHEMA",
    "SEMANTIC_RESPONSE_SCHEMA",
]
