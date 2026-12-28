# Consolidated Findings Registry

Findings were deduplicated by root cause, not by count. All six per-service High
confirmations reduce to two factory defects; a single generator defect affecting three
services is one finding with three traceability rows.

## Registry

| ID | Severity | Failure class | Root cause | Origin | Traceability |
| --- | --- | --- | --- | --- | --- |
| M01-F01 | High | `producer-wide-delivery-ack` | One producer per service; `_publish` treated producer-wide `flush()` remaining count as the request's own result and recorded only errors in callbacks. | generator | S1-H1, S2-H1, S3-H1 |
| M01-F02 | High | `unbounded-http-metric-cardinality` | Middleware used raw `request.url.path` for unmatched routes and uppercase-only methods as labels. | generator | S1-H2, S2-H2, S3-H2 |
| M01-F03 | Medium | `readiness-ignores-output-topic` | `ping()` validated only broker metadata access and ignored the configured output topic and partition leaders. | generator | S1-M1, S2-M1, S3-M1 |
| M01-F04 | Medium | `served-openapi-drifts-from-spec` | Served schema was FastAPI-generated from simplified route models; it omitted UUID format, problem media types, 422/503 declarations. | generator | S1-M2, S2-M2, S3-M4 |
| M01-F05 | Medium | `delivery-and-contract-tests-too-weak` | Generated integration tests returned on the first matching record after the HTTP call and never exercised overlapping or delayed delivery. | generator + verifier | S1-M3, S2-M3, S3-M2 |
| M01-F06 | Medium | `example-env-breaks-startup` | Example carried blank required values; settings did not ignore empty environment values and alias fallback was masked. | generator | S1-M4, S2-M4, S3-L1 |
| M01-F07 | Medium | `kubernetes-prerequisites-undocumented` | Deployment used a placeholder image and required `kafka-connection` Secret; generated README did not explain them. | generator | S1-M5, S2-L3, S3-M3 |
| M01-F08 | Low | `dod-timeout-ignored` | `_consume_event_groups` ignored the DoD `timeout_s` and called `_consume_matching` with its 20-second default while fixtures declared 30 seconds. | generator | S1-L1, S2-M3 (timeout part) |
| M01-F09 | Low | `unused-consumer-scaffolding` | Producer-only workspaces shipped a no-op consumer entrypoint, consumer metric setting/counter and consumer-only adapter surfaces. | generator | S1-L2, S2-L2, S3-L2 |
| M01-F10 | Low | `embedded-dod-definition-drift` | Generated contract test embedded a second DoD copy; envelope-schema and contract constants had multiple representations. | generator | S2-L2, S3-L3 |
| M01-F11 | Low | `problem-response-drops-headers` | Generic HTTP exception handler rebuilt a problem response without forwarding `exc.headers` (e.g. `Allow`). | generator | S2-L1 |
| M01-F12 | Low | `unhandled-500-bypasses-metrics` | Metrics middleware recorded only after `call_next` returned; unhandled exceptions skipped the increment. | generator | S1-L3, S3-L4 |
| M01-F13 | Low | `docker-build-context-leaks-dotenv` | Generated `.dockerignore` did not exclude `.env` or private dotenv variants from the build context. | generator | S1-L4 |

Severity is the highest severity assigned by any M01 reviewer for the root cause.

## Per-finding details

### M01-F01 — Kafka delivery acknowledgement (High)

- **Root cause:** a single synchronous `Producer` was shared by concurrent requests.
  `KafkaPublisherAdapter._publish` queued one record and then called
  `self._producer.flush(10.0)`. A non-zero remaining count reflects the entire producer
  queue, including records from other requests; the callback only recorded errors and
  did not signal per-record positive completion. An acknowledged record could therefore
  be reported as a 503, and a retry generated a new idempotency key and a new logical
  event.
- **Evidence:** generated `adapters/outbound/kafka.py` in S1/S2/S3 at the review
  locations (S1/S2/S3 primary verification: `kafka.py:172-192`,
  `bootstrap/app.py:125-134`); factory source before remediation:
  `packages/factory/src/service_factory/render/sources.py` (`kafka_source`).
- **Owning layer:** factory generator / generated service adapter (ratchet layer `loop`).
- **Applicability:** every generated service that publishes Kafka events concurrently.
- **Gate escape:** G5 posted once, returned after the HTTP response and observed the
  first matching record; no test drove overlapping callbacks, delayed acknowledgement,
  delivery failure, timeout or producer shutdown. G3/G4 only checked syntax, types and
  builder unit tests.
- **Prevention:** per-record `_Delivery` object with positive callback completion, one
  shared poll loop, bounded `delivery_timeout_seconds`, shutdown-only `flush`, and a
  documented ambiguous outcome after timeout. Enforced by generated
  `tests/integration/test_runtime_surfaces.py`, G5 required nodes, mutation tests and
  ratchet lesson `kafka-per-record-delivery`.
- **Independent verification:** deterministic runtime tests with a controllable
  producer; mutations restoring producer-wide flush, early return before
  acknowledgement, and shared foreign-record delivery must fail.

### M01-F02 — HTTP metric cardinality (High)

- **Root cause:** unmatched requests used `request.url.path`; the method was merely
  uppercased. Both were counter/histogram labels.
- **Evidence:** S1/S2/S3 High findings at `bootstrap/app.py:179-185` and
  `infrastructure/metrics.py:45-61`; pre-remediation `metrics_source` and app template.
- **Owning layer:** generated observability surface / factory generator (`loop`).
- **Applicability:** every generated HTTP service, including ordinary 404 traffic.
- **Gate escape:** metric coverage gates checked known series existence, not label
  cardinality or arbitrary paths/methods.
- **Prevention:** registered route templates only, fixed `unmatched` fallback, method
  allowlist with `OTHER`, numeric status fallback; normalization exists in the metric
  function and middleware. Enforced by generated runtime test, G5 required node,
  mutations for raw paths and method allowlist, and ratchet
  `bounded-http-metric-labels`.
- **Independent verification:** generate many unmatched paths and arbitrary methods and
  inspect the exported label sets; assert all labels are bounded and no user/path
  fragments appear.

### M01-F03 — Topic-aware readiness (Medium)

- **Root cause:** `ping()` called `AdminClient(...).list_topics()` and discarded the
  metadata; it never checked configured output topics, topic errors or partition
  leaders.
- **Evidence:** S1-M1, S2-M1, S3-M1 at `kafka.py:195`, `bootstrap/app.py:154`,
  `deploy/k8s/deployment.yaml:40`.
- **Owning layer:** generated adapter / readiness wiring (`loop`).
- **Applicability:** all Kafka-producing services, especially brokers with auto-topic
  creation disabled.
- **Gate escape:** healthy-path deploy/smoke gates created or expected the topic and
  never tested a missing topic or missing leader.
- **Prevention:** `OUTPUT_TOPICS` now includes every publishable event topic (not only
  produced-role events); `ping()` validates each topic's metadata error and partition
  leaders and reuses one AdminClient. Enforced by generated readiness tests that
  iterate every topic, a G5 required node, topic-blind mutation, a factory assertion
  and ratchet `topic-aware-readiness`.
- **Independent verification:** fake metadata with missing topic, topic error and
  leader `-1` must fail readiness; good metadata must pass.

### M01-F04 — Served OpenAPI contract (Medium)

- **Root cause:** FastAPI generated OpenAPI from simplified Pydantic route models. It
  declared a plain string id, FastAPI's default 422 shape, and no 503 problem response.
- **Evidence:** S1-M2, S2-M2, S3-M4 at `adapters/inbound/http.py`, `bootstrap/app.py`.
- **Owning layer:** generated HTTP contract surface (`loop`).
- **Applicability:** all generated HTTP services.
- **Gate escape:** G5 validated actual HTTP responses against spec schemas, but never
  compared the served `/openapi.json` document with the source contract.
- **Prevention:** deterministic `infrastructure/openapi.py` rendered from the normalized
  spec, served as `app.openapi_schema`; factory tests compare it with the raw source
  `contracts/openapi.yaml`; generated runtime test compares the served document with
  the canonical module. Enforced by ratchet `served-openapi-contract` and mutation
  `weakened-served-openapi`.
- **Independent verification:** assert operation ids, paths, summary, request schemas,
  response statuses, descriptions, media types and schemas match the source spec.

### M01-F05 — Generated delivery/contract tests (Medium)

- **Root cause:** the generated integration test called HTTP first and consumed until
  the first matching record. It injected an already-failing publisher for the 503 path
  rather than exercising the real adapter. It could not distinguish early 202, duplicate
  records or cross-request delivery coupling.
- **Evidence:** S1-M3, S2-M3, S3-M2.
- **Owning layer:** verifier/contract-test generation (`loop`).
- **Applicability:** all Kafka-producing services.
- **Gate escape:** G5 required one contract node with coarse positive correlation, not
  per-record ordering, acknowledgement-before-response or failure timing.
- **Prevention:** new factory-owned `test_runtime_surfaces.py` with controlled producer
  callbacks, a poll-loop lifecycle test, exactly-one-record assertions, a gated
  HTTP-level ordering/publish-once test and required G5 nodes; factory tests run it for
  both fixtures and for a synthetic consumer-only render; targeted mutations prove
  sensitivity. Ratchet lessons `kafka-per-record-delivery`,
  `bounded-http-metric-labels`, `topic-aware-readiness`, `served-openapi-contract`.
- **Independent verification:** see `REPRODUCTION.md`; tests fail when the old delivery
  criterion or other named defects are reintroduced.

### M01-F06 — Example environment (Medium/Low)

- **Root cause:** `.env.example` assigned empty values to typed/required settings;
  settings loaded empty strings; an empty `KAFKA_BOOTSTRAP_SERVERS` (the first,
  higher-priority primary alias) could mask a populated
  `<PREFIX>_KAFKA_BOOTSTRAP_SERVERS` fallback.
- **Evidence:** S1-M4, S2-M4, S3-L1 at `.env.example`, `settings.py`.
- **Owning layer:** generated configuration (`loop`).
- **Gate escape:** gates use explicit process environment or Compose values and never
  load the copied example.
- **Prevention:** valid example defaults, commented optional secrets, `env_ignore_empty=True`.
  Enforced by generated runtime test and factory assertion; ratchet
  `generated-env-example-valid`.
- **Independent verification:** copy the example to an isolated `.env`, load settings,
  then blank optional values and verify defaults/fallback still resolve.

### M01-F07 — Kubernetes prerequisites (Medium/Low)

- **Root cause:** deployment manifests intentionally use a placeholder image and a
  required Secret, but generated documentation did not state the inputs.
- **Evidence:** S1-M5, S2-L3, S3-M3.
- **Owning layer:** generated operability documentation (`loop`).
- **Gate escape:** manifests were validated statically, not applied with documented
  inputs; docs had no assertion.
- **Prevention:** generated README documents the placeholder image, `kafka-connection`
  Secret, keys, topic provisioning and readiness limits. Enforced by factory test and
  ratchet `generated-operability-docs`.
- **Independent verification:** generated README content assertion; deploy checks still
  require an operator-supplied image and Secret (known limitation).

### M01-F08 — DoD timeout consistency (Low)

- **Root cause:** generated `_consume_event_groups` ignored `timeout_s` declared by the
  DoD check; `_consume_matching` used its 20-second default.
- **Evidence:** S1-L1, S2-M3 (timeout part).
- **Owning layer:** generated integration oracle (`loop`).
- **Gate escape:** helper defaults were not cross-checked against fixture values.
- **Prevention:** correlation groups pass `max(timeout_s)` to `_consume_matching`;
  generated test reads the single DoD fixture. Enforced by factory tests and ratchet
  `dod-timeout-honored`.
- **Independent verification:** assert the generated contract test forwards `30.0` and
  no longer embeds a literal timeout copy.

### M01-F09 — Unused consumer scaffolding (Low)

- **Root cause:** templates rendered consumer entrypoint/settings/metrics for every
  service regardless of consumed-event declarations.
- **Evidence:** S1-L2, S2-L2, S3-L2.
- **Owning layer:** renderer/template capability gating (`loop`).
- **Gate escape:** unused files are syntactically and statically valid; no gate checks
  surface necessity against spec capabilities.
- **Prevention:** consumer entrypoint skipped for producer-only services; settings
  consumer port, consumer metric counter/API and adapter consumer surfaces emitted only
  for consumed events. Enforced by factory test and ratchet
  `conditional-consumer-scaffolding`.
- **Independent verification:** compare rendered PingPong and echo-chain surfaces.

### M01-F10 — Duplicated contract/DoD definitions (Low)

- **Root cause:** generated contract test embedded another DoD copy; event schemas and
  envelope constants appeared in multiple generated representations.
- **Evidence:** S2-L2, S3-L3.
- **Owning layer:** contract/test generation (`loop`).
- **Gate escape:** both copies were deterministically generated from the same spec, so
  they agreed on the happy path; edits could drift.
- **Prevention:** contract test loads `tests/fixtures/dod_checks.json`; served OpenAPI is
  a single canonical generated module; producer-only services no longer carry the
  unused envelope schema/decoder. Factory tests verify fixture loading and OpenAPI
  fidelity; ratchet `dod-fixture-single-source`.
- **Residual:** request/response Pydantic models and application dataclasses remain
  separate transport/domain representations; both are deterministically generated and
  protected, and the independent contract test validates the HTTP/event boundary.

### M01-F11 — HTTPException headers (Low)

- **Root cause:** `_problem()` did not accept headers; the generic HTTP exception
  handler dropped `exc.headers` (notably `Allow`).
- **Evidence:** S2-L1.
- **Owning layer:** generated problem-response handler (`loop`).
- **Gate escape:** no test asserted a 405 response's `Allow` header.
- **Prevention:** `_problem(..., headers=...)` and the HTTPException handler forward
  headers. Enforced by generated runtime test and ratchet
  `generated-problem-response-preserves-headers`.
- **Independent verification:** request an unsupported method on the first declared path
  and assert 405 plus `allow`.

### M01-F12 — Unhandled 500 metrics (Low)

- **Root cause:** middleware recorded only after `call_next` returned.
- **Evidence:** S1-L3, S3-L4.
- **Owning layer:** generated HTTP observability middleware (`loop`).
- **Gate escape:** no happy-path test triggered an unhandled exception.
- **Prevention:** middleware records status 500 and elapsed time before reraising;
  runtime test adds a raising route and asserts the 500 series; mutation removes the
  exceptional recording and must fail. Ratchet `unhandled-http-500-recorded`.
- **Independent verification:** ASGI test with `raise_app_exceptions=False`; assert one
  500 sample.

### M01-F13 — Docker build context (Low)

- **Root cause:** generated `.dockerignore` did not exclude `.env`.
- **Evidence:** S1-L4.
- **Owning layer:** generated infrastructure template (`harness`).
- **Gate escape:** no test inspected the build-context ignore rules.
- **Prevention:** `.env` and `.env.*` excluded while keeping `!.env.example`; factory
  test asserts ignore entries. Ratchet `dotenv-excluded-from-build-context`.
- **Independent verification:** inspect generated `.dockerignore`; a build context test
  should assert no private dotenv is eligible.
