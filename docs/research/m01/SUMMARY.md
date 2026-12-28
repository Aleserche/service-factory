# M01 — Quality Baseline Summary

Independent blind review of the three 2026-12-28 successful live-generated PingPong
services against [RUBRIC.md](RUBRIC.md). Reviews were performed in fresh isolated
reviewer contexts on anonymous copies of the workspaces, then primary-verified before
unblinding. Verdicts were fixed before the label-to-run mapping below was revealed.

## Verdicts

| Label | Run ID | Model | Functional fidelity | Correctness & robustness | Architecture & maintainability | Security & observability | Test quality | Operability | Overall | Verdict |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| S1 | `20261228T070357Z-pingpong-ad2299` | Muse Ember 1.1 | 8 | 6 | 7 | 5 | 7 | 6 | **6.5** | **Rejected** |
| S2 | `20261228T072931Z-pingpong-d2892d` | DeepSeek V4.1 Flash 1214 | 8 | 5 | 7 | 5 | 6 | 7 | **6.3** | **Rejected** |
| S3 | `20261228T073115Z-pingpong-f5182e` | Hy4.1 Flash | 8 | 5 | 7 | 4 | 6 | 7 | **6.2** | **Rejected** |

Acceptance rule (research baseline): overall >= 7.0, no Critical/High findings and no
unresolved core contract violation. **0 of 3 services are Accepted; 3 of 3 are Rejected.**

Per-service reviews: [S1](reviews/S1.md) · [S2](reviews/S2.md) · [S3](reviews/S3.md).

## Key confirmed findings

- **High (all three, shared generator origin): shared Kafka producer flush.**
  `KafkaPublisherAdapter._publish` uses one producer per service and `_publish` treats
  the producer-wide `flush(10.0)` remaining count as the request's own delivery result.
  With overlapping requests, an acknowledged pong can return 503 because another
  request's record is still queued; a client retry generates a new `ping_id` and can
  create an additional logical pong. Locations cited:
  `pingpong/src/pingpong/adapters/outbound/kafka.py:172-192`,
  `pingpong/src/pingpong/bootstrap/app.py:125-134`.
- **High (all three, shared generator origin): unbounded HTTP metric cardinality.**
  Unmatched routes fall back to raw `request.url.path`, and the method is only
  uppercased (no allowlist), so arbitrary traffic creates unbounded counter/histogram
  series. Locations cited: `pingpong/src/pingpong/bootstrap/app.py:179-185`,
  `pingpong/src/pingpong/infrastructure/metrics.py:45-61`.
- **Shared-origin note:** the Kafka adapter, application bootstrap and metrics files
  are byte-identical across S1–S3, and the same logic is already present in the
  factory's shared generator code at
  `packages/factory/src/service_factory/render/sources.py:366-386,567-583` and
  `packages/factory/src/service_factory/templates/golden_path/src/__package__/bootstrap/app.py.j2:179-185`.
  The recurrence is a generator-output defect, not three independent model choices;
  all six per-service confirmations and all three Rejected verdicts stand.
- **Medium (common): readiness checks only broker metadata.** The Kafka `ping()` call
  obtains generic metadata and does not verify the configured `pong` topic or partition
  leaders, so a pod can be Ready while `/ping` cannot publish.
- **Medium (common): served OpenAPI drifts from the contract.** The route declares a
  plain string `ping_id` and omits the contract's `application/problem+json` 422 and 503
  problem responses.
- **Medium (common): tests do not prove the critical delivery properties.** Tests do
  not verify per-record acknowledgement ordering, exactly one matching pong per request,
  overlapping publish callbacks, or exercise the real adapter's failure path.
- **Other recurring findings:** blank `.env.example` values fail settings validation
  when copied, Kubernetes manifests require an undocumented image override and
  `kafka-connection` Secret, unused consumer scaffolding and duplicated contract
  definitions add drift, and (S1/S3) unhandled exceptions bypass HTTP metric recording.

## Verification notes

- Every Critical/High finding was re-checked against the staged source by the primary
  agent; all six are **confirmed** (2 per service, 0 disproven). Details are appended
  under `Primary verification` in each review.
- All finding rows carry existing `file:line` evidence; dimension means and verdict
  arithmetic agree with the rubric.
- The reviewer commands were static checks only: unit tests, Ruff and `ty` could not run
  because the review environment had no workspace dependencies (`pytest`, project
  packages) installed. Docker/Kafka/Kubernetes runtime gates were not rerun; G1–G9 pass
  is recorded in the run reports but is not acceptance evidence.

## Reviewed inputs and retention

Each reviewer snapshot is the VM workspace at `/srv/factory/runs/<run_id>/workspace/`
excluding `.factory/`, copied read-only before review. The referenced workspaces remain
retained on the Docker VM; no generated source is committed to this repository. Each
snapshot digest is the SHA-256 of the sorted per-file `sha256sum` manifest over all
regular files in the snapshot (`find . -type f -print0 | LC_ALL=C sort -z | xargs -0
sha256sum | sha256sum`).

| Label | Retention path | Reviewed snapshot digest (SHA-256) |
| --- | --- | --- |
| S1 | `/srv/factory/runs/20261228T070357Z-pingpong-ad2299/workspace/` | `a50dabb076561c6e0f231de01257956b231d0878d103cb7dc9cf502c607ea92c` |
| S2 | `/srv/factory/runs/20261228T072931Z-pingpong-d2892d/workspace/` | `7631b9509e6ee39620fb1e81546503bf35d2e4a4cdbef03650c4dbe655bf901a` |
| S3 | `/srv/factory/runs/20261228T073115Z-pingpong-f5182e/workspace/` | `3999975232e474917fa44e5dc59a80fe1aa2e40b578e42d67d46a85b81487ba9` |

Spec/contracts snapshot (`specs/pingpong`, same for all three): SHA-256
`8278c4a71439eb3b35d302d6d39ddc3ccc1afcc249c07ad75fcac4ce715ae6de`.

## Limitations

- One independent reviewer per service: inter-rater variance was not measured.
- Isolation is context isolation, not an OS security sandbox; reviewers were instructed
  not to inspect the repository, run metadata, other reviews or mapping, and workspaces
  were stripped of `.factory/` metadata and checked for model/run identifiers.
- Scores are point-in-time judgments on one fixture (`specs/pingpong`) and one generation
  set. The research-baseline bar deliberately does not certify production readiness.

## Acceptance records

Explicit economics v1 acceptance input for these three runs is stored outside the
committed pipeline defaults at the gitignored path `runs/m01-acceptance.json`
(`quality_threshold: 7.0`, `reviewer: "m01-independent-reviewer"`). Because all three
services are rejected, the cohort acceptance count is zero and `Cost per Accepted
Service` is unavailable with a zero-denominator reason until accepted services exist.
