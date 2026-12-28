# Remediation Plan

## Scope and constraints

- Fix the shared generator, templates and factory-owned gates; do not hand-edit
  generated services.
- Fix Critical/High first, then contract violations, repeated Medium findings and
  low-risk recurring findings.
- Keep architecture boundaries and protected files intact.
- Add no new runtime dependencies or broad framework abstractions.
- Keep checks service-agnostic; PingPong-specific values are spec-derived.
- Do not weaken existing gates; strengthen G5 required nodes.

## Adopted changes

| Finding | Minimal change | Location |
| --- | --- | --- |
| F01 | Per-record `_Delivery` event + callback result, shared poll thread, bounded wait, shutdown-only flush, close lifecycle, Kafka timeout documentation | `render/sources.py:kafka_source`, generated `docs/architecture.md`, `README.md` |
| F02 | Route-template allowlist, fixed unmatched fallback, method allowlist + `OTHER`, status fallback, middleware pass of route template | `render/sources.py:metrics_source`, `bootstrap/app.py.j2` |
| F03 | Reused AdminClient metadata; validate configured output topics, topic errors and partition leaders | `render/sources.py:kafka_source` |
| F04 | Generate canonical OpenAPI module from normalized spec; serve it via `app.openapi_schema`; compare with raw source contract in factory tests | `render/sources.py:openapi_source`, `infrastructure/openapi.py.j2`, `bootstrap/app.py.j2` |
| F05 | Factory-owned runtime surface tests with controllable fake producer/metadata and ASGI checks; add their nodes to G5 required list | `render/sources.py:runtime_tests_source`, new test template, `gates/runner.py` |
| F06 | Valid example defaults, commented optional secrets, `env_ignore_empty=True` | `.env.example.j2`, `settings.py.j2` |
| F07 | README deployment section for placeholder image, Secret keys, topic/permission prerequisites, readiness scope | `README.md.j2` |
| F08 | Pass each DoD group's declared timeout into consume deadline | `render/sources.py:integration_tests_source` |
| F09 | Skip consumer entrypoint for producer-only services; conditional consumer port/counter/metric API and adapter consumer-only surfaces | `render/renderer.py`, `render/sources.py`, templates |
| F10 | Contract test loads protected DoD fixture; canonical served contract; no unused producer-only event schema/decoder | `render/sources.py`, `tests/integration/test_runtime_surfaces.py.j2` |
| F11 | Forward exception headers through problem responses | `bootstrap/app.py.j2` |
| F12 | Record 500 and duration on middleware exceptional path before reraising | `bootstrap/app.py.j2` |
| F13 | Exclude `.env` and `.env.*` from Docker context while retaining `.env.example` | `.dockerignore.j2` |

## Gate and ratchet changes

- G5 now requires, in addition to the generated contract node, fourteen factory-owned
  runtime nodes covering Kafka acknowledgement ordering, isolation, failure, timeout,
  exactly-one record, poll-loop lifecycle, close/flush lifecycle, readiness, metric
  bounds, 500 recording, HTTP ordering/publish-once, header preservation, served
  OpenAPI and example environment loading.
- The resume guard now verifies both factory-owned rendered test files against the
  current render, preserving crash/resume integrity.
- The ratchet ledger gained 12 executable lessons pinned in `REQUIRED_LESSONS`.
- Existing verifier/evidence/approval boundary anchors are unchanged.
- Template manifest: template version bumped `0.2.0` → `0.3.0`; manifest file hashes,
  digest vectors, demo approval fixture and test constants updated coherently.

## Rejected alternatives

- **Prompt-only fixes:** rejected; instructions do not enforce acknowledgement ordering
  or label bounds and are not executable regression checks.
- **Hand-fix generated services:** rejected by the task and would hide generator causes.
- **Claim end-to-end exactly-once:** rejected; producer idempotence does not prevent a
  client retry from creating a new logical event. The ambiguous timeout outcome and
  absence of a stable idempotency key are documented instead.
- **Retry inside the HTTP request on timeout:** rejected because retries with new event
  identifiers can duplicate logical events without a specification-level idempotency
  token.
- **Add a full Kafka framework or new dependencies:** rejected; the generated adapter
  keeps `confluent-kafka` and uses its callbacks.
- **Remove all Kafka consumer code from the SDK:** kept consumer adapter only when the
  service declares consumed events; integration tests use a local test-support consumer
  so producer-only runtime surfaces remain clean.
- **Change M01 scores/verdicts:** rejected; original evidence is immutable.
