"""Spec parsing, deterministic validation and verdict helpers."""

from service_factory.spec.corpus import (
    CorpusCaseResult,
    CorpusReport,
    ExpectedError,
    ExpectedFile,
    ExpectedSpec,
    run_rejection_corpus,
)
from service_factory.spec.deterministic import RULE_IDS, run_deterministic_validation
from service_factory.spec.models import (
    ApiOperation,
    ApiResponse,
    CheckResult,
    DeterministicValidation,
    EventSpec,
    HttpSmokeCheck,
    KafkaEventCheck,
    NormalizedSpec,
    ValidationFinding,
    ValidationVerdict,
    compute_spec_digest,
    verdict_from_deterministic,
)

__all__ = [
    "RULE_IDS",
    "ApiOperation",
    "ApiResponse",
    "CheckResult",
    "CorpusCaseResult",
    "CorpusReport",
    "DeterministicValidation",
    "EventSpec",
    "ExpectedError",
    "ExpectedFile",
    "ExpectedSpec",
    "HttpSmokeCheck",
    "KafkaEventCheck",
    "NormalizedSpec",
    "ValidationFinding",
    "ValidationVerdict",
    "compute_spec_digest",
    "run_deterministic_validation",
    "run_rejection_corpus",
    "verdict_from_deterministic",
]
