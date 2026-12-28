# ADR: Review Evidence Identity and Scoped Review Reuse (M02 Workstream D)

- **Status:** Proposed for research review only. Not implemented, not enabled, and not approved for production integration.
- **Date:** 2026-12-28
- **Scope:** M02 review deduplication research for independent quality review evidence.
- **Related documents:**
  - [M01 Rubric](../../m01/RUBRIC.md)
  - [M01 re-evaluation summary](../../m01-reevaluation/SUMMARY.md)
  - [M01 acceptance records](../../m01-reevaluation/acceptance-records.md)
  - [M01 economic report](../../m01-reevaluation/economic-report.md)
  - [Review reuse threat model](REVIEW_REUSE_THREAT_MODEL.md)

## Context

M01 re-evaluation produced three independently reviewed PingPong services that share
byte-identical protected generator files and differ mainly in writable service files.
Reviewers found the same shared-code risks in all three snapshots, but one finding had
different severities: R2 rated synchronous publish/probe worker-pool starvation
**High**, while R1 and R3 rated the same protected code **Medium**. R2 scored 6.8 and
was Rejected; R1 scored 7.0 and R3 scored 7.2 and were Accepted. The re-evaluation
explicitly records this as a material inter-rater severity limitation and notes that
G1–G9 pass is not Accepted Service.

The repository already has digest-bound evidence and narrow reuse primitives:

- `service_factory.gates.identity.gate_input_digest` computes a canonical digest over
  `schema_version`, `gate_id`, a `GateSourceSnapshot` manifest (paths, file modes,
  content SHA-256, symlink paths), `source_scan_complete`, gate definition, environment
  digest and runtime identity (factory version, Python executable/version and
  `ruff`/`ty`/`pytest` versions). Volatile cache/build/coverage paths are excluded, and
  an incomplete scan or symlink is represented rather than silently ignored.
- `service_factory.gates.reuse.find_reusable_gate` is restricted to G3–G5, requires the
  latest row for the gate to be a `pass` with the same `input_digest`, validates the
  `GateEvidence` model, and re-checks every artifact's SHA-256 and containment under the
  run directory. A newer `fail` or missing digest, missing/changed/out-of-root artifact
  or corrupt row disables reuse. Reuse is traced as `gate_reused`.
- `service_factory.approvals` binds human approval to spec, plan, DoD, template manifest
  and factory version digests; replay approvals are checked against current digests.
- M01 acceptance records bind each verdict to a workspace snapshot digest, rubric
  SHA-256, factory Git SHA, run ID, reviewer identity, review-evidence file digest and
  explicit rule outcome.

Review reuse must extend these ideas without turning a full review verdict into a
portable boolean. Review is judgment over code, configuration, operational assumptions
and a rubric; code identity alone is not sufficient evidence identity.

## Decision

### 1. Define review evidence identity explicitly

Every review record is content-addressed and contains at least:

| Field | Purpose | Alignment with existing concepts |
| --- | --- | --- |
| `schema_version` | Reject unknown/legacy record shapes | `gate_input_digest` schema version |
| `unit_kind`, `unit_id`, `scope` | Identify the review split and exact file/component scope | Gate definition/ID |
| `subject_digest` | Canonical manifest of reviewed files (relative path, mode, SHA-256), excluding volatile paths | `scan_gate_source`/`GateSourceSnapshot` |
| `dependency_closure_digest` | Canonical sorted set of `(node_id, digest, edge)` for all transitive dependencies | Extends source digest beyond the component's own files |
| `spec_digest`, `contracts_digest` | Specification and contract surface used by the review | `compute_run_digests`/M01 manifest |
| `config_digest` / `operational_assumptions_digest` | Deployment, runtime settings, probe/timeout budgets, resources, broker/environment assumptions | Analogue of `environment_digest` |
| `template_manifest_digest`, `factory_git_sha` | Generator/template provenance | Approvals and M01 acceptance records |
| `rubric_digest`, `protocol_digest`, `prompt_digest` | Review rule set and instructions, so rule changes invalidate prior judgments | Rubric SHA-256 in M01 records |
| `reviewer_context` | Reviewer identity, model/provider, session or isolation reference | M01 reviewer identity/session fields |
| `findings[]` | Individually identified findings with severities, evidence anchors, impacts, fixes and provenance | M01 finding schema |
| `scores`, `verdict` (review units only) | Unit review output, never a reusable acceptance decision | M01 review output |
| `artifacts[]` | Relative path and SHA-256 of supporting evidence files | `FileDigest` and `reuse._artifacts_are_intact` |
| `created_at`, `provenance` | Audit trail and origin (`new`, `propagated`, `inherited`, `adjudicated`) | Run trace/evidence conventions |

Canonicalization must use the repository's canonical JSON/SHA-256 primitives
(`factory_harness.digests`), sorted keys and relative POSIX paths. An evidence identity
contains both a **subject identity** (what was reviewed) and a **context identity**
(how/what rules it was reviewed under). A record's own digest is computed after
population and verified on read; caller-supplied digests are never trusted without
recomputation from the live snapshot.

### 2. Split review into four units

| Unit | Scope | Outputs | Reuse unit |
| --- | --- | --- | --- |
| **Shared Component Review (SCR)** | One shared protected component or set of files/templates with an explicit component manifest and dependency closure; includes only spec/contract slices and operational-assumption predicates relevant to that component | Component findings, evidence, supported assumptions; no service acceptance and no service dimension verdict | Component review record keyed by component subject + dependency closure + relevant spec/rubric/config/protocol identity |
| **Service-specific Review (SSR)** | Writable service files and service-local configuration, pinned to exact shared-component identities; service behavior against spec | Service findings and service-level evidence; may consume SCR findings but must record applicability and severity context | Service review record keyed by service snapshot + pinned components + service config + spec/rubric |
| **Integration Review (IR)** | Cross-component wiring, contracts, deployment manifests (`compose`, Kubernetes), runtime configuration, operational assumptions and end-to-end integration risk | Integration findings; references but does not replace deterministic gate evidence | Integration record keyed by service + composition + deployment/config/assumptions + spec/rubric |
| **Acceptance Adjudication (AA)** | Apply current rubric rule to current applicable evidence and findings | Explicit acceptance record with rule checks, evidence references, invalidation/conflict status and decision | **Never reused as a cache entry.** Recomputed deterministically for each acceptance decision |

SCR, SSR and IR may produce scores/verdicts for their bounded unit, but only AA can
produce an Accepted/Rejected acceptance outcome. AA is a deterministic rule application,
not a new subjective review.

### 3. Dependency-aware invalidation

Model review inputs as a directed graph with explicit node digests and edges:

- `component -> dependencies` (shared libraries, generated templates, upstream files);
- `service -> components`, `service -> spec/contracts`;
- `integration -> service`, `integration -> deployment/config/operational assumptions`;
- `acceptance -> all current SCR/SSR/IR evidence + rubric`.

Rules:

1. Recompute the subject manifest and the **transitive dependency closure** from the
   current live snapshot; do not trust cached closure values from the evidence record.
2. A review unit is fresh only when its complete subject identity and context identity
   match the current computed values.
3. Any digest change invalidates that unit and every unit that depends on it. Unaffected
   units in an independent branch remain reusable, subject to partial-reuse rules below.
4. A dependency change invalidates the parent even when the parent's own files are
   byte-identical (for example, component `A` unchanged while dependency `B` changed, or
   a lockfile/dependency version changed without changing `A`'s source digest).
5. Unknown, missing, cyclic-without-resolution or unreadable dependencies fail closed
   (no reuse), matching the incomplete-scan/symlink fail-closed behavior in
   `source_manifest.py` and `runner.py`.
6. Path/symlink handling follows the existing gate snapshot conventions: mode changes
   matter, volatile caches do not, symlinked or unreadable scan roots disable reuse, and
   symlink target contents are not silently read as reviewed material.

### 4. Partial evidence reuse

Partial reuse is limited to **evidence**, not verdicts:

- **Exact full-unit reuse:** an SCR/SSR/IR record may be reused as reviewed input only
  when its complete subject + dependency + context identity is fresh and its artifacts
  are intact. Even then, AA recomputes acceptance.
- **Individual finding reuse:** a previously confirmed finding may be reused/carried
  into another service or a new snapshot when the causal component digest, finding
  evidence anchors (path, line range, file SHA-256) and relevant dependency closure are
  unchanged and the finding's claim still matches the evidence. It must retain
  `origin_review_id`, `origin_finding_id`, `propagated_from` and confirmation status.
- **Unchanged branch reuse:** if only service `S` or one deployment file changes,
  unrelated shared-component review records whose closure is unaffected remain usable.
- **Scores and absence of findings:** neither scores nor "no findings" statements are
  partially reused. An invalidated unit must be re-reviewed; absence of a finding in one
  review is not proof that a defect is fixed in another or later snapshot.

Any inherited finding that has not been re-checked in the new acceptance context is
marked `inherited_unverified`, not `passed`.

### 5. Shared finding propagation

Findings on a shared component have a stable, content-derived finding identity plus an
explicit scope:

- A **component finding** applies to every service that pins the same component subject
  and whose dependency closure contains it.
- Propagation is explicit and recorded per service occurrence with
  `origin_review_id`, `propagated_from`, `applicable`, severity context and evidence
  anchor status. It cannot be dropped or silently reclassified.
- If a service's context makes a finding inapplicable, the occurrence is recorded as
  `not_applicable` with the assumption evidence and reviewer/adjudicator rationale;
  it is not automatically cleared.
- A finding discovered in a service-specific review that reveals a shared component
  defect is promoted to the shared registry for propagation to all matching services.
- Conflicting assessments are retained, not deduplicated away. Shared findings are
  inputs to each service's AA, not a shared acceptance verdict.

### 6. Severity is context-sensitive, not a reusable constant

Severity depends on the finding mechanism plus operational context (deployment, probe
timeouts, worker/concurrency limits, traffic assumptions, broker behavior, exposure).
A finding record stores:

- the observed mechanism and evidence;
- the severity assigned;
- the explicit context/assumption predicates under which that severity was assigned;
- severity provenance (reviewer or adjudication rationale).

Rules:

1. Propagating a shared finding across services propagates the mechanism and evidence,
   not an unqualified severity label.
2. A service may assign a different severity only with a recorded context difference
   and rationale; a lower severity may not be copied from another service.
3. Cross-service severity disagreement on the same component and context is a conflict.
   AA fails closed: conservative highest severity applies for the acceptance decision
   and the record is flagged for second-opinion/human review until resolved.
4. The AA acceptance rule uses the effective severity per service after context
   evaluation and must show the context digest and rationale for any downgrade.

### 7. Evidence tampering and stale-review detection

- **Tamper detection:** verify record digest, artifact `FileDigest` SHA-256s, path
  containment under the evidence root (reject traversal/absolute escapes), JSON shape
  and field types, and that current subject/dependency digests recompute to the stored
  values. A mismatch, missing artifact, unreadable file, corrupt row or symlink loop
  rejects the evidence and records a rejection reason; it never degrades to partial
  trust.
- **Stale detection:** compare the stored subject/context/dependency/spec/rubric/config/
  assumption/factory/protocol digests with current values. Any mismatch, unknown
  dependency, missing evidence unit or unresolved conflict makes the review stale. A
  stale record cannot contribute to acceptance. Detected staleness is recorded with an
  explicit reason code, not silent eviction.
- **Append-only audit:** acceptance records retain the evidence identity of every input
  and the reason for any reuse/invalidation. A later review does not erase prior
  findings, especially negative ones.
- **No "latest pass wins":** unlike narrow gate reuse, a later contradictory review
  must not let an older or lower-severity result be selected arbitrarily. Latest
  complete, fresh, conflict-resolved evidence is required.

### 8. Reused individual confirmed findings vs full verdict

| Item | May be reused? | Conditions and limits |
| --- | --- | --- |
| Confirmed finding (mechanism, evidence anchor, impact, fix) | **Yes, as a finding input** | Shared component identity and evidence anchors unchanged; dependency closure unchanged; provenance and applicable context recorded; severity re-evaluated per context; confirmation status explicit |
| Component-level evidence / assumptions | **Yes, as scope evidence** | Exact component subject + dependency + relevant spec/rubric/config/protocol identity match; artifacts intact |
| Scores | **No for a new acceptance** | Scores belong to the reviewed scope and rubric; AA/review must re-score or explicitly re-evaluate affected dimensions |
| Full review verdict (Accepted/Rejected) | **No as acceptance** | Retained as historical evidence only; AA recomputes the rule outcome. Even for an exact snapshot match, record the prior verdict as a reference and re-run AA checks |
| Acceptance decision | **Never reused** | Must be recomputed from current rubric and current applicable evidence/findings |

### 9. Negative scenarios and required behavior

| Scenario | Expected behavior |
| --- | --- |
| **Same code, different operational assumptions** | Component finding propagates, but severity/assumption context is not copied blindly. Each service records its own context and effective severity; AA uses the service-specific context. If assumptions differ, the review is not considered exact-identity reusable for acceptance. |
| **Dependency change without component digest change** | Dependency-closure digest changes, so the component review and all dependents are invalidated/stale. Reuse is denied with `dependency_changed` even though the component files are byte-identical. |
| **Rubric change** | `rubric_digest` mismatch invalidates all prior review evidence and AA must use the new rubric. No acceptance from old rubric; full verdict is not reusable. |
| **Config change** | Any unit whose config/operational-assumption digest includes the change is invalidated; for example a deployment change invalidates IR (and AA), while an unrelated SCR may remain if its declared assumptions are unchanged. Changed config never silently inherits acceptance. |
| **Stale evidence** | Identity mismatch, missing dependency, expired/unknown scope or unresolved conflict marks evidence stale and blocks reuse/acceptance with an explicit reason. |
| **Evidence tampering** | Modified record, artifact hash mismatch, out-of-root path, corrupt/missing file or forged severity/provenance is rejected and quarantined; no acceptance based on it. |
| **Severity cross-service mispropagation** | Copying R1/R3's Medium to R2 (or R2's High to R1/R3) without context evidence is detected as a severity provenance/context mismatch. AA fails closed, retains the conflict and flags for second opinion rather than flipping acceptance. |
| **Reused finding used as full acceptance** | A reused individual finding may inform AA, but a cached verdict/acceptance cannot satisfy AA; acceptance is recomputed and requires complete fresh evidence for every dimension. |
| **Full verdict reused across snapshots** | Identity mismatch rejects the verdict as stale; only explicitly eligible findings with intact evidence may be carried forward. |
| **G1–G9 pass presented as acceptance** | Gate evidence is not review evidence; AA requires current independent review evidence and does not treat gates as acceptance. |

### 10. Decision: do not auto-integrate into the production pipeline

This ADR is a research artifact. We **do not** wire review reuse into production
pipeline defaults, gates, approvals, CLI behavior, persistence schemas or automatic
acceptance. Reasons:

- M01 already demonstrates judgment/severity variance on identical shared code; a naive
  cache could convert that variance into a false acceptance or false rejection.
- Review evidence has richer identity (rubric, reviewer, assumptions, dependency
  closure, partial findings) than the existing deterministic gate reuse path, and its
  failure modes are covered by a deterministic research PoC (`scripts/m02_review_reuse_poc.py`) but have not been validated by a production security review or owner approval.
- The current repository default must continue to require fresh independent review for
  acceptance; G1–G9 and gate reuse remain unchanged.

**Integration gate:** any future production integration requires explicit owner
approval, a separate implementation plan, the deterministic PoC/negative-test suite
from the threat model passing, fail-closed defaults, audit logging, and a human-owned
approval boundary. Until then, review reuse remains optional research/manual tooling at
most, with no automatic acceptance authority.

## Alternatives considered

1. **Reuse full review verdict by snapshot digest only.** Rejected: misses dependency,
   rubric, config, reviewer-context and severity changes; would reproduce false
   acceptance and inter-rater mispropagation.
2. **Cache by component file digest only.** Rejected: violates dependency-aware
   invalidation; identical files can sit behind changed dependencies or operational
   assumptions.
3. **Deduplicate findings by severity/count without identity.** Rejected: discards
   provenance, evidence anchors and context differences; conflicts become invisible.
4. **Treat G1–G9 gate passes as review acceptance.** Rejected: M01 shows all three
   services passed G1–G9 while one was rejected by quality review; gates and review have
   different semantics.

## Consequences and open questions

- Positive: review effort can focus on changed components and service-specific code;
  shared findings become traceable and consistently propagated; acceptance remains
  auditable and fail-closed.
- Cost: maintaining dependency graph/closure digests, context assumptions and evidence
  anchors; handling conflicts and second-opinion review; storing immutable evidence.
- Open: exact schema/naming, canonical manifest format, key-based signing vs local
  digest-only integrity, expiry policy, and how reviewer model changes affect context
  identity. These are deferred to the threat model/PoC and require owner direction.
