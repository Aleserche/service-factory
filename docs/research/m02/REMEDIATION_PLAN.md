# M02 Remediation Plan

Minimal architecture-correct fixes in owning factory layers; no generated workspace
edits, no service-name branches, no prompt-budget changes, no gate weakening.

| Priority | Finding | Owning layer / files | Minimal remediation | Why not the rejected alternative |
| --- | --- | --- | --- | --- |
| 1 | NEW-01 worker-pool starvation (High) | `render.sources:http_source`, app/logging/settings templates, runtime tests | Bounded `PublishGate` (semaphore + admission timeout + dedicated bounded executor + cancellation-safe permit release), async liveness/metrics, dedicated bounded readiness executor, fast 503 overload, executor shutdown | Making `/ping` async alone would still block the event loop; merely making liveness async would leave worker/parallel publish capacity unbounded |
| 2 | NEW-02 poller supervision | `render.sources:kafka_source`, app health, runtime tests | Track poller failure, sanitized log, fail pending waiters, reject new publishes promptly, unhealthy in liveness/readiness | Periodic process restart on Kafka outage would amplify availability loss; silent retry without failing waiters leaves callers hung |
| 3 | NEW-03 pre-parse body limit | app template middleware, settings/spec surfaces, runtime tests | Pure ASGI middleware with spec-derived byte limit and worst-case escaped field headroom; enforce declared and counted chunks; 413 problem; replay accepted body | Trusting Content-Length alone misses chunked/invalid header/lying length; client-side validation is not enforceable by factory |
| 4 | NEW-04 readiness deadline/side-effect | `kafka_source:ping`, app readiness, Compose template/docs, runtime tests | One read-only metadata lookup under single deadline (<2 s), no topic-scoped lookup, explicit `kafka-init` provisioning + auto-create disabled in Compose; app bounded off-loop readiness with one-slot guard | Per-topic fallback with remaining budget still risks side-effect topic creation; sync readiness consumes shared workers |
| 5 | NEW-05 observability | `kafka_source`, `metrics_source`, app exception handler, runtime tests | Ack metric in positive callback; bounded `EventPublishError.reason`; failure counter with fixed labels; trace-id + reason log | Renaming counter avoids metric semantics but loses actual acknowledged count; unbounded reason/path labels create cardinality risk |
| 6 | NEW-06 OpenAPI metadata/oracle | spec normalization (`openapi_info` excluded from frozen semantic digest), render context, `openapi_source`, app public `openapi()` override, factory/runtime tests | Preserve source title/version; serve canonical document via public override; test actual HTTP response and compare factory-rendered contract to source spec including info | Private FastAPI cache hook broke on upgrade; self-referential object comparison cannot detect drift |
| 7 | NEW-07 Compose hardening | `compose.yaml.j2`, docs/tests | Healthcheck targets internal `kafka:19092`; auto-create disabled; one-shot `kafka-init` creates listed topics; API/consumer depend on completion | Original failure claim was contradicted by retained G7 evidence; no service behavior change beyond safer topology |
| 8 | NEW-08 native client logging | logging template, runtime tests | Handler-level endpoint redaction filter for native Kafka diagnostics; docs updated | Suppressing all client logs loses diagnostics; only documenting the leak leaves secret/endpoint exposure |
| 9 | residual M01-F05 | `render.sources:integration_tests_source`, verifier tests | Controlled pre-POST offsets per partition, unique marker/key, `_consume_all_matching` through bounded observation window, validate all records, assert exactly one; document finite-window proof boundary; real-broker mutation test | Checking only fake enqueue count cannot detect broker duplicates; returning at first match hides duplicates |

## Non-goals

- NEW-09a/b are model-authored writable domain findings; fixing them in a generated workspace is prohibited and changing generation prompts is out of M02 scope. They remain Low residuals for acceptance/next benchmark.
- No universal production framework, no cross-service exactly-once promise, no autonomous review reuse in production.

## Evidence coupling

Every fix has factory-owned behavioral regression node(s), at least one targeted mutation
proving sensitivity, a G5 required node when runtime behavior is involved, and a ratchet
lesson with owning layer/public symbols. See `ENFORCEMENT.md` and `MUTATION_EVIDENCE.md`.
