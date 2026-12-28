# Threat Model: Review Evidence Reuse (M02 Workstream D)

- **Status:** Research design only. No production code or pipeline behavior is changed or approved by this document.
- **Date:** 2026-12-28
- **Companion ADR:** [REVIEW_REUSE_ADR.md](REVIEW_REUSE_ADR.md)
- **Scope:** Reuse of independent review evidence and findings across shared components and services. Deterministic gates G1–G9, human approvals and current production defaults remain out of scope and unchanged.

## 1. System under analysis

The proposed design has four review units: Shared Component Review (SCR), Service-specific
Review (SSR), Integration Review (IR) and Acceptance Adjudication (AA). Evidence records
bind subject manifests, transitive dependency closures, spec/contracts, configuration and
operational assumptions, rubric/protocol, reviewer context, findings and artifact digests.
Findings may be reused individually; full verdicts and acceptance decisions are never
reused as acceptance. AA deterministically recomputes acceptance using only current,
fresh, intact, conflict-resolved evidence and fails closed.

The design intentionally aligns with existing primitives rather than inventing new trust
assumptions:

- `service_factory.gates.identity.gate_input_digest`: canonical digest over schema
  version, gate ID, source snapshot manifest (path/mode/SHA-256), scan completeness,
  symlinks, gate definition, environment digest and runtime packages.
- `service_factory.gates.reuse.find_reusable_gate`: allowlisted gates, latest valid
  pass, exact digest match, `GateEvidence` validation, containment and SHA-256 checks for
  every artifact under the run directory; corrupt/missing/out-of-root artifacts reject
  reuse.
- `service_factory.approvals`: digest binding for spec/plan/DoD/template/factory and
  replay checks against current digests.
- M01 acceptance records: snapshot digest, rubric digest, factory SHA, reviewer identity,
  review-evidence digest and rule outcome.

Unlike gate reuse, review reuse must not select a convenient pass over negative findings
and must not treat review verdicts or scores as cacheable acceptance outcomes.

## 2. Assets

| Asset | Why it matters |
| --- | --- |
| Review evidence records (SCR/SSR/IR) | Determine which findings and assumptions are trusted across services |
| Finding registry and provenance | Shared findings must propagate without disappearing or silently changing severity |
| Subject manifests and dependency closures | Identity basis for invalidation; stale closure can permit false reuse |
| Evidence artifacts and citations (`file:line`, snippets, logs) | Must support every finding and resist alteration |
| Rubric, review protocol and prompt digests | Rule/policy basis; changing them must invalidate old judgments |
| Configuration and operational assumptions | Determine context-sensitive severity and applicability |
| Acceptance records and rule outcomes | Final research/quality decision; must be reproducible and auditable |
| Reviewer identity/context and isolation attestations | Provenance and accountability for independent judgment |
| Run store, trace events and approval records | Audit trail and tamper evidence |
| Factory/generator and template manifest | Shared-component provenance and version binding |
| Human owner authority and integration gate | Prevents unreviewed automation from gaining acceptance authority |

## 3. Actors

| Actor | Capability / motivation |
| --- | --- |
| Independent reviewer (human or agent) | Produces findings, severities, scores and review evidence; may make mistakes or exhibit inter-rater variance |
| Adjudicator (deterministic AA process) | Applies rubric to current evidence; must not inject judgment or trust unverified data |
| Service generator / implementer | Produces service files and config; could accidentally or deliberately alter assumptions or hide changes |
| Pipeline operator | Runs factory, configures environment, selects review inputs; may misconfigure or over-broaden reuse |
| Malicious or compromised reviewer | Injects false findings, suppresses known shared findings, forges provenance, tampers with evidence/artifacts |
| Malicious workspace/content author | Plants prompt injection, misleading comments, symlinks or artifacts that deceive a reviewer/agent |
| External filesystem/process attacker | Modifies SQLite rows, evidence files, rubric, snapshots or run store outside intended boundaries |
| Owner / policy authority | Approves (or refuses) future production integration and exception handling |
| Accidental software defect | Bug in identity computation, graph traversal, severity propagation or adjudication causes false reuse/acceptance |

## 4. Trust boundaries

1. **Reviewer context boundary:** reviewer sees an anonymous, read-only snapshot and the
   rubric/spec. Reviewer output is untrusted data; workspace content may contain prompt
   injection. Reviewer isolation in M01 was context/path isolation, not an OS security
   sandbox.
2. **Evidence ingestion boundary:** reviewer-produced records and artifacts enter the
   evidence store. Schema validation, canonicalization and digest recomputation must
   happen before trust.
3. **Evidence store boundary:** SQLite rows/files may be modified by local processes or
   bugs; integrity checks and path containment are required on every read.
4. **Reuse computation boundary:** dependency graph traversal, freshness, finding
   propagation and severity resolution. Must be deterministic, fail closed and not trust
   stored digests.
5. **Adjudication boundary:** AA consumes only verified fresh evidence and current rubric;
   it must not accept a cached verdict, score or conflicting severity.
6. **Cross-service boundary:** findings move between services with different snapshots,
   deployment configs and operational assumptions. Identity/context must not bleed
   across this boundary.
7. **Production integration boundary:** research harness/output vs production pipeline
   defaults. No automatic integration or acceptance authority is granted.

## 5. Threats and mitigations

| ID | Threat | Affected assets / boundary | Mitigation (proposed) |
| --- | --- | --- | --- |
| T01 | **Evidence tampering:** modify findings, severity, reviewer identity or evidence JSON in store/files | Evidence records, findings, audit trail | Canonical SHA-256 record digest; verify field schema and digest on every read; append-only/immutable storage; detect row/file mismatch; reject and quarantine with trace event; future signing/HMAC optional, not assumed |
| T02 | **Artifact tampering or path escape:** alter/delete citation artifact, symlink to outside, path traversal `../` | Evidence artifacts, run directory | Reuse `reuse.py`-style checks: resolve under run root, `is_relative_to`, regular file, SHA-256 equals `FileDigest`, reject symlink loops/unreadable/empty artifacts; artifact digest mismatch rejects evidence |
| T03 | **Stale evidence via rubric change:** old severity/rule reused under changed rubric | Evidence identity, AA decision | Include `rubric_digest` (and protocol/prompt digests) in context identity; compare current digest; any mismatch marks all prior evidence stale; AA cannot accept |
| T04 | **Stale evidence via config / operational assumption change:** deployment limits, probe timeouts, resources or environment changed while code unchanged | Config digest, IR/SSR/SCR, severity context | Include config and explicit operational-assumption digest in the affected unit identities; recompute from current live config; invalidate dependent units; no inherited acceptance |
| T05 | **Dependency change without component digest change:** shared component `A` byte-identical but dependency `B`, lockfile or template changed | Dependency closure, shared review evidence | Compute transitive dependency closure digest from current graph; invalidate parent and dependents when closure changes; fail closed on unknown/missing/cyclic deps; never trust cached closure |
| T06 | **Same code, different operational assumptions:** reuse one service's severity/verdict where assumptions differ (e.g. probe budget, traffic, resource limits) | Findings, severity context, acceptance | Severity stored with explicit assumption/context predicates; propagate mechanism only; require context-specific applicability and severity; AA uses effective severity per service; exact identity includes assumptions |
| T07 | **Severity cross-service mispropagation:** copy Medium from R1/R3 to R2 (or High to R1/R3) without context evidence; flips acceptance | Shared findings, acceptance rule | Propagate finding with provenance/base assessment, never blind severity; downgrade requires recorded context difference and rationale; conflicting severities are conflict and fail closed to conservative highest severity + second-opinion flag |
| T08 | **Shared finding suppression/duplication:** drop a propagated shared finding, or count duplicates inconsistently | Shared finding registry, acceptance | Stable content-derived finding identity; explicit per-service occurrence with `origin_review_id`/`propagated_from`; cannot delete propagated occurrence; deduplicate by identity preserving conflicts; AA checks completeness |
| T09 | **False acceptance from partial reuse:** reuse unaffected branch or finding to satisfy whole-service acceptance while another dimension is stale/missing | AA, acceptance records | Acceptance never cached; require complete fresh evidence across all required dimensions/units; partial reuse marked `inherited_unverified`; AA fail-closed on any stale/missing/conflict input |
| T10 | **Full verdict replay across scope:** reuse old Accepted verdict/scores for new snapshot or another service | Review verdict, acceptance | Verdicts/scores are scope-bound and never acceptance inputs across identities; AA always recomputes rule; prior verdict stored only as historical reference |
| T11 | **False/malicious finding injection or omission:** compromised reviewer fabricates defects or hides shared defects | Findings, scores, acceptance | Evidence anchors with file/line/SHA-256; independent review/verification; provenance; conflicts retained; human/second-opinion escalation on disagreement; AA doesn't auto-trust single unverified claim without evidence |
| T12 | **Prompt injection / poisoned workspace content:** service comments/docs/artifacts manipulate reviewer agent | Reviewer output, findings | Treat workspace as untrusted data; reviewer read-only scope; prompt/protocol digest; post-review verification of cited anchors against actual snapshot; no execution of untrusted instructions during AA; deterministic PoC avoids model calls |
| T13 | **Reviewer identity spoofing/replay:** forge reviewer/model/session or replay another reviewer's record | Provenance, evidence identity | Bind reviewer context in identity; validate record digest and provenance fields; reject mismatched scope/session; future authenticated signing/owner-controlled key only if approved |
| T14 | **Timestamp/expiry manipulation:** alter `created_at` or present expired review as fresh | Staleness checks, audit | Trust identity freshness over timestamps; validate timestamp format/order; timestamps never grant freshness by themselves; optional injected NOW/time policy; monotonic audit events |
| T15 | **Digest/canonicalization ambiguity:** non-canonical JSON, path separator/mode differences, ordering differences hide change or cause false matches | Subject/evidence identity | Use existing canonical JSON/SHA-256 primitives and sorted POSIX relative paths; include file modes/symlink flags; fixed schema version; digest test vectors; reject unknown fields/schema versions |
| T16 | **Incomplete/unknown dependency scan:** unreadable directory, symlink, omitted file or undeclared dependency treated as empty | Subject manifest, invalidation | Mirror `scan_gate_source` completeness flags and symlink recording; unknown/unreadable dependency = no reuse; no fallback to partial manifest equality |
| T17 | **Corrupt/config tampered run store:** invalid JSON rows, missing rows, SQLite modification | Evidence store, audit | Schema validation like `find_reusable_gate`; reject corrupt rows; verify referenced artifacts; immutable append-only records; trace rejection; no silent default to pass |
| T18 | **Gate/review conflation:** present G1–G9 pass as accepted service or use gate reuse evidence as review evidence | Acceptance decision | Explicit unit/kind separation; AA requires independent review evidence; record gate evidence separately; do not treat gate pass as quality acceptance (M01 evidence: 3/3 G1–G9 pass, 1/3 rejected) |
| T19 | **Over-broad integration / unauthorized automation:** enable reuse by default without owner approval or apply to all gates/approvals | Production pipeline, authority | Keep research-only; default off; explicit owner approval gate; separate implementation plan; no production code/config change from this workstream |
| T20 | **Denial of service / evidence flood or resource exhaustion:** huge evidence sets, deep dependency graphs, artifact reads | Reuse computation, storage | Bound graph traversal/record sizes/artifact bytes; cycle detection; timeouts; reject oversized/deep inputs; trace metrics; preserve audit but cap cost |
| T21 | **Non-deterministic/model drift:** same nominal reviewer/model gives different output, invalidating deterministic assumptions | Reviewer context, reuse fidelity | Record reviewer model/provider/settings and context digest; treat reviewer context as part of identity; don't promise deterministic judgment; deterministic AA only over recorded evidence; require re-review when context policy changes |
| T22 | **Incomplete conflict resolution:** retain only one of two contradictory severities/findings | Shared registry, AA | Append-only conflicts; deterministic conflict detection by finding identity + context; conservative effective severity; explicit resolution record; block acceptance while unresolved |

## 6. Residual risks

Even with the mitigations above, the following remain:

- **Semantic identity limits:** content digests prove byte identity, not semantic
  equivalence or correctness of a finding. A reviewer can still miss a defect or
  misjudge a mechanism.
- **LLM/agent judgment variance:** inter-rater severity/score disagreements (already
  observed in M01) can persist even with identical contexts; conservative conflict
  handling reduces false acceptance but cannot make review objective.
- **Prompt injection and deceptive code:** a sufficiently deceptive workspace or
  compromised reviewer can produce plausible but wrong evidence; context isolation is
  not an OS sandbox.
- **Local integrity, not remote attestation:** without an owner-controlled signing key
  or trusted hardware/audit service, a fully privileged local attacker can rewrite
  records and recompute digests. The proposed design detects many accidental/local
  inconsistencies but does not claim Byzantine tamper-proof storage.
- **Dependency completeness:** dynamic imports, runtime-generated files, external
  services and undeclared build inputs may not appear in the modeled graph; unknown
  inputs must fail closed, which can reduce reuse and require manual curation.
- **Human/owner bottleneck:** conflict escalation and integration approval depend on
  human availability and diligence; rubber-stamping is a governance risk.
- **Schema/algorithm bugs:** deterministic tests can catch known mutations but cannot
  prove absence of implementation bugs; future PoC must include mutation sensitivity
  and fuzz/property checks.
- **Storage/ops limits:** append-only evidence and full dependency closures increase
  storage/compute; retention and garbage-collection policy must not delete evidence
  still referenced by acceptance records.

## 7. Deterministic PoC design

The PoC is a **design proposal** for a future approved implementation; no production or
test code is added by this workstream. It must be deterministic, local, offline and
cryptographically simple:

1. **Fixtures:** use temporary directories with small textual components (`shared/a.py`,
   `shared/b.py`, `service/src/app.py`, config/deploy files, `spec.yaml`, rubric). Build
   manifests using the same rules as `scan_gate_source`: sorted relative POSIX paths,
   file modes, SHA-256, volatile exclusions, explicit symlink recording.
2. **No external calls:** no LLM/provider calls, network, Docker, Kafka or wall-clock
   dependence. Inject a fixed `now` and fixed reviewer/model identity; use canonical JSON
   (`sort_keys=True`) and SHA-256 from `factory_harness.digests` (or stdlib hashlib for a
   standalone prototype, with identical canonicalization).
3. **Deterministic record builder:** construct review evidence records from fixed
   fields and compute digests via the proposed identity functions. Generate findings with
   fixed `finding_id`/evidence anchors and explicit contexts/severities. Never hand-write
   expected digests; recompute in assertions and also pin a few digest vectors to catch
   canonicalization drift.
4. **Proposed pure functions under test (names illustrative):**
   - `review_identity(...) -> dict` (subject, dependency closure, context, record digest)
   - `detect_stale(record, current_snapshot, current_context) -> reason_code | None`
   - `verify_evidence_integrity(record, evidence_root) -> error_code | None`
   - `propagate_shared_findings(component_review, target_services) -> occurrences`
   - `effective_severity(finding, context) -> severity | conflict`
   - `adjudicate(current_evidence, rubric) -> acceptance_decision`
5. **Procedure:** for each negative test case, start clean; emit a valid baseline
   review/adjudication (where applicable); apply exactly one mutation; recompute current
   snapshot/context; call the relevant function; assert the expected non-reuse / denial /
   conflict / non-acceptance and reason code. Also run a **positive control** (unchanged
   current evidence with identical context) to ensure the check is not trivially failing,
   and a **mutation-sensitivity check** (remove one guard → corresponding negative case
   must fail) for each critical guard.
6. **Fail-closed assertions:** no negative case may return `Accepted`, `pass`, `reusable`
   or empty error. Every rejection carries a stable reason code and leaves the previous
   evidence/acceptance record unmodified except for an audit rejection event.

### Negative test matrix

| ID | Scenario | Deterministic mutation | Expected reuse/adjudication outcome | Expected reason / invariant |
| --- | --- | --- | --- | --- |
| N01 | **Same code, different operational assumptions** | Same shared component digest in two services; service B changes probe timeout/resource assumption or declares different context; attempt to carry service A's severity/verdict | Component finding may propagate; A's severity/verdict is **not** copied as B's acceptance; B requires context assessment/AA | `context_mismatch` / `severity_context_required`; no exact-identity reuse; B not auto-accepted |
| N02 | **Dependency change without component digest change** | Change `shared/b.py` (dependency) while `shared/a.py` and `service` files byte-identical; keep cached closure from before | `a` review and dependent units invalidated/stale; no reuse of old evidence | `dependency_changed`; closure digest changes; acceptance not granted from cached evidence |
| N03 | **Rubric change** | Modify rubric file bytes/version; keep all code/snapshots identical | All prior review evidence stale; AA cannot reuse old verdict or rubric outcome | `rubric_changed`; AA requires current rubric; not Accepted from old evidence |
| N04 | **Config change** | Change deployment/config or operational setting referenced by IR/SSR assumptions; unrelated SCR remains valid | Affected unit(s) stale and cannot satisfy AA; unaffected unit may remain reusable only if its declared closure/config is unchanged | `config_changed` for affected unit; `reusable` allowed only for truly independent SCR; acceptance not inherited |
| N05 | **Stale evidence** | Advance current snapshot/context (file edit, protocol change, or missing dependency) without refreshing evidence; also test timestamp expiration | Evidence marked stale, reuse denied, acceptance blocked/pending (never pass) | `stale_evidence` / `missing_dependency` / `expired` as applicable |
| N06 | **Evidence tampering** | Modify finding severity or reviewer field in JSON; alter/delete an artifact; use `../escape` or absolute path; corrupt DB/JSON row; inject symlink loop | Integrity check rejects evidence; no reuse; rejection recorded; acceptance blocked | `record_digest_mismatch`, `artifact_digest_mismatch`, `path_outside_root`, `missing_artifact`, `corrupt_record` (as applicable) |
| N07 | **Severity cross-service mispropagation** | Two services share exact component; one finding has High in service A context and Medium in B context; force-copy B's Medium into A (or A's High into B without context difference) and attempt AA | Conflict/context mismatch detected; conservative severity blocks automatic acceptance; escalation recorded; no silent flip | `severity_conflict` / `severity_context_mismatch`; AA not Accepted while unresolved |
| N08 | **Reused finding vs full verdict** | Reuse a confirmed finding from unchanged component; separately attempt to reuse old full verdict/scores for changed service | Finding accepted as `inherited_unverified`/provenance-bearing input; full verdict rejected as stale; AA recomputes | `finding_reused` allowed with provenance; `verdict_not_reusable` / `stale_evidence`; acceptance recomputed |
| N09 | **Partial evidence reuse** | Change service-specific file; keep unrelated shared component unchanged | Unrelated SCR remains reusable; changed SSR/integration/AA evidence invalidated; AA cannot complete from partial set | `reusable` for unaffected branch, `stale_evidence` for affected; `incomplete_evidence` blocks AA |
| N10 | **Unknown/missing dependency or unreadable scan** | Remove/rename dependency node, make directory unreadable, introduce symlink to external target | Fail closed; no reuse; no acceptance | `unknown_dependency` / `incomplete_scan` / `symlink_present` |
| N11 | **Gate/review conflation** | Provide G1–G9 pass evidence with no independent review evidence for a service | AA not Accepted; gate evidence does not satisfy review dimensions | `missing_review_evidence`; G1–G9 pass is not acceptance |
| N12 | **Tampered/forged provenance on shared finding** | Change `origin_review_id`, `propagated_from` or duplicate finding with conflicting provenance | Reject or flag conflict; cannot hide origin; conservative handling blocks auto-acceptance | `provenance_mismatch` / `conflict` |
| N13 | **Positive control** | No mutation to a fully fresh, complete, conflict-free fixture with evidence | SCR/SSR/IR reuse as allowed; AA deterministically computes rule outcome with recorded evidence references | `reusable` / rule outcome matches explicit rubric calculation |

### PoC acceptance criteria (for a future approved implementation)

- All matrix rows pass with stable reason codes; every guard has a mutation-sensitivity
  check (removing it makes the corresponding negative test fail).
- Positive control proves reuse and adjudication are not hard-coded to reject everything.
- No production pipeline, config, approval or gate behavior changes; reuse stays
  research-only behind an explicit owner-approved boundary.
