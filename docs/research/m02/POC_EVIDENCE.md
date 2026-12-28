# M02 Review Reuse PoC Evidence

- **ADR:** `workstreams/REVIEW_REUSE_ADR.md` (proposed research only; not integrated into production acceptance).
- **Threat model:** `workstreams/REVIEW_REUSE_THREAT_MODEL.md`.
- **PoC script:** `scripts/m02_review_reuse_poc.py` (research-only; not imported by production code or gates).
- **Deterministic result:** `poc/review_reuse_poc_result.json`; self-test + pytest node `packages/factory/tests/test_m02_review_reuse_poc.py::test_review_reuse_poc_negative_and_positive_cases`.
- **Command:** `uv run python scripts/m02_review_reuse_poc.py` → exit 0, `passed: true`, no failures; `uv run pytest -q packages/factory/tests/test_m02_review_reuse_poc.py` passes.

## Model implemented

Review evidence is content-addressed over subject identity (scope, file manifest digest,
transitive dependency closure digest) and context identity (unit kind/id, factory SHA,
template manifest digest, spec/contracts/config/assumptions/topology/runtime/capability
digests, rubric/protocol digests, reviewer identity, evidence epoch), plus sealed record
integrity and artifact digests. Reuse returns unit evidence only (`unit_evidence_only`),
never acceptance; `acceptance_reuse_decision` always returns non-reusable recompute.
Individual confirmed findings may be reused only as `inherited_unverified`
`confirmed_finding_input` when their full context identity and subject digest still
match; current severity is not copied from the reused record.

## Negative/positive scenario results

| Scenario | Result |
| --- | --- |
| Exact identity positive control | reusable unit evidence only (never acceptance) |
| Identical code, different operational assumptions | rejected (`assumptions_digest_changed`) |
| Dependency digest changed, component files identical | rejected (`dependency_closure_changed`) |
| Rubric version changed | rejected (`rubric_digest_changed`) |
| Configuration changed | rejected (`config_digest_changed`) |
| Stale evidence epoch | rejected (`evidence_epoch_changed`) |
| Record tampering (changed verdict without reseal) | rejected (`tampered_record_integrity`) |
| Evidence artifact tampered | rejected (`artifact_digest_mismatch`) |
| Different deployment topology | rejected (`topology_digest_changed`) |
| Same code/different context finding reuse | rejected (empty; severity not propagated) |
| Confirmed finding with identical context | reused as research evidence with provenance |
| Path traversal artifact path | rejected (`path_outside_root`) |
| Missing evidence artifact | rejected (`artifact_missing`) |
| Corrupt record shape | rejected (`corrupt_record`) |
| Incomplete source scan | rejected (`incomplete_scan`) |
| Symlink present | rejected (`symlink_present`) |
| Missing/unknown dependency resolution | rejected (`missing_dependency`) |
| Provenance tampering (finding provenance edited without reseal) | rejected (`tampered_record_integrity`) |
| Cached service verdict/acceptance | never reusable (`acceptance_adjudication_always_recomputed`) |

**Decision:** research validates the fail-closed identity/dependency model and shows why
component digest alone is insufficient; automatic review reuse remains **not integrated**
in the production acceptance pipeline pending separate owner approval.
