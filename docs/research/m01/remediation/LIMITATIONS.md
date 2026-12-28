# Known Limitations

## Verification environment

- No paid live model calls were run.
- Docker-gated tests require a workspace-local `DOCKER_CONFIG` and `UV_CACHE_DIR`
  because the sandbox makes the default Docker buildx activity directory read-only;
  with that override the Docker-backed suite passed (see `VERIFICATION.md`). Without
  the override the Docker-gated tests cannot run in the sandbox.
- Kafka broker integration tests that require a live broker were not added to the
  deterministic mutation suite; deterministic fakes cover callback ordering and
  failure/timeout semantics. The existing broker-backed gates retain their prior
  behavior.
- The independent review was performed by a fresh-context coding agent, not a human
  reviewer. It is context-isolated and did not receive implementer conclusions as
  established truth, but it shares the same model/runtime family. See
  `INDEPENDENT_REVIEW.md`.

## Remaining architectural limits

- Producer idempotence plus per-record acknowledgement does not provide end-to-end
  exactly-once delivery. A client retry after a timeout can still create a new logical
  event; the service documents the ambiguous outcome and the absence of a stable
  idempotency key. Safe retry requires an idempotency mechanism outside this contract.
- Readiness proves broker reachability, output topic metadata and partition leadership.
  It does not prove publish ACLs or authorization.
- The generated OpenAPI contract is derived from the normalized spec, not a byte copy of
  the source YAML. Descriptions, operation ids, paths, response media types, schemas and
  request schemas match the source contract in deterministic tests; arbitrary
  source YAML extensions are not served. The `info` title/version are normalized to
  `<service> API`/`0.1.0` and `openapi` to `3.1.0`; source `info` metadata is not stored
  in `NormalizedSpec`. The factory comparison intentionally covers executable contract
  paths and schemas, not that display metadata.
- Request/response Pydantic models and application dataclasses remain separate
  transport/domain generated representations. They are protected and deterministically
  generated from one spec, and contract tests validate the boundary independently.
- Kubernetes manifests still require an operator-provided image and Secret. The
  remediation documents the prerequisites; it does not claim a one-command cluster
  deploy.
- The required HTTP ordering/publish-once runtime node assumes that the smoke operation
  publishes an event. That is true for the current golden-path fixtures; a future
  specification whose smoke operation intentionally publishes nothing would need that
  node adapted to its declared contract.
- Consumer-only specifications are supported by the runtime surface tests and the
  generated contract test no longer requires a produced result event, but no new
  broker-backed consumer-only fixture was added to the held-out corpus.
- Existing M01 service verdicts stay Rejected until a new live re-evaluation and
  independent blinded review.

## Residual open findings

No confirmed High finding remains unaddressed at the factory level. Residual risk is
limited to the architectural limits above and to the fact that live models can still
produce new, different failure classes not observed in M01. New failure classes require
new executable lessons; the ratchet does not autonomously generate lessons.
