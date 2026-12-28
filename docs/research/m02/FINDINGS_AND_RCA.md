# M02 Consolidated Findings Registry and Root Cause Analysis

Full field-by-field evidence (including per-file digests and detailed source chains) is
in `workstreams/WORKSTREAM_B_RCA.md`. This document is the canonical deduplicated
registry and M02 remediation mapping. Historical M01 reviews/verdicts remain unchanged.

## Shared-code verification

All 40 protected files are byte-identical across R1/R2/R3 (`.factory/protected_manifest.json`
verified by recomputing SHA-256 for 120 files). Protected-set digest:
`sha256:44dd4ece93bcb21bf359762a8fc6b098010472392646041d0f1df08caafbd8fa`. RCA
relevant-subset digest (17 cited protected files):
`sha256:ee39fbfb20b9b31589728f3d50559bb89b1da0f5330afac7185a273c522372de`. Model-writable
files differ: NEW-09 is model-specific, not shared generator code.

`NEW-07` correction: R3's claim that Compose Kafka healthcheck fails with non-default
`KAFKA_HOST_PORT` is not confirmed; retained G7 evidence shows all runs used non-default
random ports and Kafka was healthy. Changing the healthcheck to the internal listener is
defensive hardening only, not a confirmed failure-class fix.

## Registry (deduplicated by root cause)

| M02 ID | Source finding(s) | Failure class | Shared? | Severity (adjudicated/M02) | Root cause | Owning layer | M02 action |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M02-F01 | NEW-01 | `worker-pool-probe-starvation` | yes | **High** (3/3 reviewers, adjudicated) | Sync publish waits up to 10 s on shared AnyIO pool with sync health/metrics routes, no concurrency cap; probes starve and liveness restarts healthy process | generator (loop) | **Fixed**: bounded gate + dedicated executor, async isolated probes, bounded readiness |
| M02-F02 | NEW-02 | `poller-failure-unsupervised` | yes | Medium | Poll exception silently exits only callback loop; readiness uses separate metadata; pending/new publishes wait full timeout | generator (loop) | **Fixed**: supervise poller, fail pending/new publishes, unhealthy in liveness/readiness |
| M02-F03 | NEW-03 | `unbounded-request-body-before-parse` | yes | Medium | 256-char field limit only after framework reads/parses full JSON body; no early byte ceiling/chunked handling | generator (loop) | **Fixed**: pre-parse ASGI middleware with spec-derived limit, 413 problem, chunked/invalid length enforcement |
| M02-F04 | NEW-04 | `readiness-timeout-budget-and-side-effect` | yes | Medium | Two sequential metadata calls each 2 s budget exceed probes; topic-scoped lookup can create missing topic; sync handler blocks | generator (loop) | **Fixed**: single bounded read-only metadata call, no topic lookup side effect, dedicated bounded readiness executor/deadline, explicit Compose provisioning |
| M02-F05 | NEW-05 | `late-ack-metric-and-undifferentiated-503-logging` | yes | Medium/Low | `events_produced_total` incremented by waiter only on HTTP success; all 503 logs identical without trace id/reason | generator (loop) | **Fixed**: callback-side ack metric, bounded reason allowlist + failure counter, trace-id logs |
| M02-F06 | NEW-06 | `openapi-metadata-drift-and-self-referential-test` | yes | Low | Embedded OpenAPI title hardcoded `"<service> API"` not source `info`; runtime test compared app schema to same object | generator (loop) | **Fixed**: normalize info title/version into render context, public `openapi()` override, HTTP `/openapi.json` test + factory source-contract comparison |
| M02-F07 | NEW-07 | `compose-kafka-healthcheck-host-listener` | yes | Low/hardening (unconfirmed) | Healthcheck used `localhost:9092` host listener while advertised endpoint is host-mapped port | generator (loop) | **Hardened**: internal `kafka:19092` healthcheck, auto-create disabled, explicit `kafka-init` topics |
| M02-F08 | NEW-08 | `native-kafka-client-endpoint-logging` | yes | Low | Native confluent/librdkafka diagnostics bypass application logging and can print broker endpoint | generator (loop) | **Fixed**: handler-level endpoint-redaction filter + test |
| M02-F09a | M01-F05 residual | `delivery-and-contract-tests-too-weak` | yes | Medium | Real-broker test returned on first matching record; exactly-one assertion only on fake enqueue list | generator/verifier (loop) | **Fixed**: controlled offsets, unique correlation, bounded observation window, count==1 assertion, real-broker mutations |
| NEW-09a | R1 Low | model-specific comment/domain timestamp semantics | no (R1 writable domain) | Low | `ponged_at` comment says ack instant but value sampled before publish | model-authored domain (not factory-owned) | Not factory-fixed; acceptance Low finding, no prompt optimization in M02 |
| NEW-09b | R2 Low | model-specific timestamp grammar over-acceptance | no (R2 writable domain) | Low | `datetime.fromisoformat` accepts broader grammar than RFC 3339 comment | model-authored domain (not factory-owned) | Not factory-fixed; documented residual; no prompt optimization in M02 |

Deduplication notes: NEW-01 and NEW-04 are distinct root causes (worker-pool starvation/
no admission cap vs readiness multi-call deadline/side-effect) but interact; NEW-03 and
NEW-05 share generator surface but distinct root causes; NEW-09 split into two distinct
model-local causes; no factory changes target service-specific domain code (no
PingPong-specific branches).

## Per-finding required fields (confirmed shared findings)

### M02-F01 / NEW-01 — worker-pool starvation

- **Severity:** High (independent adjudication, High confidence).
- **Evidence:** `adapters/inbound/http.py:31–35`, `adapters/outbound/kafka.py:77,140–143`,
  `bootstrap/app.py:159–178`, `deploy/k8s/deployment.yaml:40–55`; local reproduction
  blocked `/health/live` >0.5 s with 40 blocked publishes (default AnyIO tokens 40).
- **Root cause:** blocking acknowledgement wait executes on sync route worker threads
  shared with health/metrics; no bounded publish admission or isolated health routes.
- **Affected artifacts:** generated HTTP adapter, app bootstrap, Kafka adapter, runtime
  contract tests, docs/manifests.
- **Shared component digest:** protected-set `44dd4ece…`; relevant subset `ee39fbfb…`.
- **Origin / owning layer:** generator defect / loop.
- **Preconditions:** broker degradation or delayed acks, sufficient concurrent publish
  load (>= worker-pool capacity) and no external concurrency bound; probe timeouts shorter
  than publish wait.
- **Gate escape:** G5 runtime tests never saturated publish concurrency or measured probe
  responsiveness; G8 smoke ran once.
- **Remediation:** `PublishGate` bounded semaphore/dedicated executor with short
  admission timeout and cancellation-safe release; async liveness/metrics; readiness in
  bounded executor with deadline; overload 503.
- **Enforcement:** `render.sources:http_source`, `runtime_tests_source`,
  `gates.runner:_FACTORY_CONTRACT_TEST_NODES`; ratchet `bounded-publish-and-async-probes`.
- **Regression requirements:** liveness/metrics remain responsive with full publish
  capacity; overload returns bounded 503; readiness bounded; mutation gate bypass fails.
- **Applicability beyond PingPong:** every generated HTTP+Kafka publishing service (and
  any synchronous route with blocking waits).

### M02-F02 / NEW-02 — unsupervised poller

- **Severity:** Medium (all three original reviewers; M02 confirmed).
- **Evidence:** `kafka.py:104–115,128–144,146–171`; `bootstrap/app.py:163–174`; pre-fix
  reproduction: poller dead, readiness OK, new publish waited timeout.
- **Root cause:** poll loop catches `Exception` and returns without state/log/pending
  failure; readiness checks metadata via another client.
- **Affected artifacts:** Kafka adapter, app health wiring, runtime tests.
- **Shared digest/origin/layer:** shared protected code / generator / loop.
- **Preconditions:** poll-loop exception (client/runtime fault) while broker metadata
  remains reachable/healthy.
- **Gate escape:** no test injected poll exception; smoke only happy path.
- **Remediation:** track poller failed flag, log sanitized event, fail pending
  deliveries, reject new publishes promptly, expose unhealthy to liveness/readiness.
- **Enforcement:** `kafka_source`, `runtime_tests_source`, required G5 nodes; ratchet
  `supervised-kafka-poller`.
- **Regression requirements:** test pending waiter unblocks, new publish rejects with
  reason, readiness/liveness fail, poller failure mutation fails.
- **Applicability:** every generated Kafka publisher/consumer-adjacent service.

### M02-F03 / NEW-03 — pre-parse request byte limit

- **Severity:** Medium.
- **Evidence:** `http.py:14–17,31–33`, `bootstrap/app.py:73–89,191–198`,
  `entrypoints/api.py:13–18`, `compose.yaml:3–11`, `service.yaml:8–17`; reproduction:
  200 KB JSON and chunked body reached parsing then 422.
- **Root cause:** field maxLength check only in Pydantic after full body read/parse;
  no pre-parse byte budget or streamed/chunked enforcement.
- **Affected artifacts:** app ASGI middleware, settings, openapi/spec surfaces, runtime
  tests, docs.
- **Shared digest/origin/layer:** shared/generated/loop.
- **Preconditions:** oversized or chunked request body; attacker or buggy client;
  absence of upstream size limit (provided manifests expose app directly).
- **Gate escape:** G5/gate checks sent valid/small invalid bodies; no boundary or
  chunked body tests.
- **Remediation:** spec-derived `max_request_body_bytes` with escaped-field headroom;
  pure ASGI middleware buffers only up to limit, rejects 413 before JSON parsing,
  handles chunked/missing/invalid Content-Length, replays accepted body.
- **Enforcement:** `renderer:render_workspace`, `spec_surfaces:_request_body_limit_bytes`,
  `runtime_tests_source`, G5 nodes; ratchet `pre-parse-request-byte-limit`.
- **Regression requirements:** oversized JSON, chunked stream, invalid Content-Length
  rejected 413 problem; exact boundary accepted; mutation disabling limit fails.
- **Applicability:** every generated HTTP service.

### M02-F04 / NEW-04 — readiness deadline and side effects

- **Severity:** Medium.
- **Evidence:** `kafka.py:146–160`, `compose.yaml:15–25`,
  `deploy/k8s/deployment.yaml:40–47`; reproduction: two `list_topics` calls each full
  timeout including topic-scoped `pingpong.pongs.v1`.
- **Root cause:** missing topic triggers second list_topics with fresh full timeout
  (total 2× budget) and topic-scoped metadata request can trigger broker auto-creation;
  sync readiness handler.
- **Affected artifacts:** Kafka adapter ping, app readiness route, Compose/K8s
  provisioning, docs/tests.
- **Shared digest/origin/layer:** shared/generated/loop.
- **Preconditions:** slow/missing topic during cold start/recovery; broker auto-create
  enabled/default; probe budgets near per-call timeout.
- **Gate escape:** healthy deploy created topic; no missing/slow metadata tests.
- **Remediation:** single read-only all-topic metadata call under one deadline (<2 s
  Compose/3 s K8s), validate every topic/leader without topic-scoped lookup, dedicated
  bounded readiness executor + timeout, explicit Compose `kafka-init` with auto-create
  disabled, docs for K8s provisioning.
- **Enforcement:** `kafka_source`, `runtime_tests_source`, `render_workspace`, G5 nodes;
  ratchet `bounded-readiness-without-topic-creation`.
- **Regression requirements:** one bounded call/no topic argument, bounded app deadline,
  liveness unaffected while readiness blocks; topic lookup mutation fails.
- **Applicability:** every Kafka-enabled generated service.

### M02-F05 / NEW-05 — late ack metrics and failure correlation

- **Severity:** Medium/Low (R3 Low, R1/R2 Medium).
- **Evidence:** `kafka.py:128–144`, `bootstrap/app.py:34–50,92–100`,
  `infrastructure/metrics.py:43–47`; reproduction: late ack → metric increments 0.
- **Root cause:** metric incremented by HTTP waiter after wait success instead of in
  delivery callback; single 503 log without trace id/reason; no failure-reason metric.
- **Affected artifacts:** Kafka adapter, metrics, app exception handler, runtime tests.
- **Shared/origin/layer:** shared/generated/loop.
- **Preconditions:** delivery ack after HTTP timeout, or any publish failure incident.
- **Gate escape:** no latency/timeout ack test or log/metric correlation assertion.
- **Remediation:** increment `events_produced_total` in callback on `err is None`; add
  `EventPublishError.reason`, bounded reason allowlist, `event_publish_failures_total`,
  log `reason` and response `trace_id`; no secrets/payloads.
- **Enforcement:** `kafka_source`, `metrics_source`, `runtime_tests_source`, G5 nodes;
  ratchet `callback-ack-metrics-and-correlated-failures`.
- **Regression requirements:** late ack counted once; failure reason metric + 32-char
  trace id; bounded labels; mutations late-ack/reason fail.
- **Applicability:** all generated publisher services.

### M02-F06 / NEW-06 — OpenAPI metadata and oracle

- **Severity:** Low.
- **Evidence:** `infrastructure/openapi.py:8–18`, `bootstrap/app.py:219–220`,
  `tests/integration/test_runtime_surfaces.py:522–524`; reproduction served title
  `pingpong API` vs source `PingPong`.
- **Root cause:** rendered OpenAPI ignored source `info`; app used private FastAPI cache
  mutation; test compared same object constant to app.
- **Affected artifacts:** spec normalization (`openapi_info` excluded from semantic spec
  digest), render context/source, app OpenAPI override, runtime/factory tests.
- **Shared/origin/layer:** shared/generated/loop.
- **Preconditions:** any contract metadata divergence/future schema drift or framework
  upgrade.
- **Gate escape:** test oracle was self-referential; factory test omitted `info`.
- **Remediation:** carry source title/version into render context (without mutating
  frozen semantic spec digest), override public `FastAPI.openapi()` to serve canonical
  object, test actual HTTP `/openapi.json`, factory compares generated info/paths to raw
  source contract.
- **Enforcement:** `spec_surfaces`, `sources:openapi_source`, `runtime_tests_source`,
  existing ratchet `served-openapi-contract` (updated regression).
- **Regression requirements:** served HTTP document equals canonical contract; factory
  source-contract metadata comparison; mutation metadata drift/weakened override fails.
- **Applicability:** all generated HTTP services.

### M02-F07 / NEW-07 — Compose Kafka healthcheck hardening

- **Severity:** Low/hardening (original Medium claim unconfirmed by retained G7).
- **Evidence:** `compose.yaml:12,33–34,47,54`; retained G7 runs with random non-default
  `KAFKA_HOST_PORT` (44841/48433/37145) succeeded.
- **Root cause/claim:** healthcheck bootstrapped `localhost:9092` host listener instead
  of internal `kafka:19092`; actual failure claim contradicted by retained evidence.
- **Remediation/enforcement:** internal listener healthcheck, explicit `kafka-init`,
  auto-create disabled; `test_compose_healthcheck_and_topic_provisioning` and mutation.
- **Applicability:** all generated Compose stacks.

### M02-F08 / NEW-08 — native Kafka endpoint logging

- **Severity:** Low.
- **Evidence:** `docs/architecture.md:48`, `kafka.py:79,101,120`; dynamic probe showed
  native librdkafka diagnostics can contain broker endpoint.
- **Root cause:** application logging promise did not cover native Kafka client logger.
- **Remediation/enforcement:** handler-level endpoint redaction filter, tests; ratchet
  `kafka-client-log-endpoint-redaction`.
- **Applicability:** all generated services using confluent-kafka.

### M02-F09a / M01-F05 residual — real-broker exactly-one verification

- **Severity:** Medium (residual).
- **Evidence:** `tests/integration/test_contract.py:617–647,683–699,758–769`,
  `test_runtime_surfaces.py:287–301`; R2 Medium, R3 Medium; M01 residual.
- **Root cause:** consume helper returned first matching record and closed consumer;
  exactly-one assertion only counted fake producer enqueue calls.
- **Affected artifacts:** generated integration contract test, G5 required nodes,
  factory mutation/verifier tests.
- **Shared/origin/layer:** shared/generated/verifier-loop.
- **Preconditions:** any duplicate record generation/mutation on real broker; multiple
  partitions or neighboring runs can mask/confuse naive first-match checks.
- **Gate escape:** G5 passed on first match; no duplicate/offset/marker isolation test.
- **Remediation:** offset window from pre-POST high watermark per partition, unique
  marker/key correlation, collect all matching across partitions through bounded
  observation window, validate every record contract, assert exactly one per group,
  document finite-window proof boundary; factory verifier tests + mutations.
- **Enforcement:** `integration_tests_source`, `gates.runner:_FACTORY_CONTRACT_TEST_NODES`;
  ratchet `contract-exactly-one-observation-window`.
- **Regression requirements:** duplicates, wrong correlation key, wrong topic, delayed
  duplicate in window fail; premature return/count-skip mutations detected; real-broker
  baseline pass + mutations fail.
- **Applicability:** every generated Kafka event contract.

### NEW-09a/b — model-specific domain findings (not factory-owned)

- **NEW-09a (R1 Low):** `domain/ping.py:89–95,113–119,137–140` comment labels
  `ponged_at` acknowledgement instant while sampled pre-publish; contract only requires
  date-time. Not shared; model-authored writable file; no factory change (no generation
  prompt optimization in M02). Residual acceptance Low.
- **NEW-09b (R2 Low):** `domain/entities.py:81–96` `fromisoformat` accepts space
  separator/non-RFC3339 grammar; test weak. Confirmed by execution; not shared; model
  writable file; residual acceptance Low.

## Gate escape summary

All shared findings escaped because G5/runtime contract tests only covered happy-path
single request, fake enqueue, positive metadata and self-referential schema checks; no
tests saturated concurrency, injected poller failure, bounded request bodies, checked
probe deadlines, counted late acks, compared source contract metadata or counted all
real-broker records over an observation window. M02 moves each check into protected
generator output, G5 required nodes, factory tests and ratchet lessons with mutation
sensitivity.
