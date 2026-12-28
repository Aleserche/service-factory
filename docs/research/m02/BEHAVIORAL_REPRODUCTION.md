# M02 Behavioral Reproduction Evidence

- **Date:** 2026-12-28
- **Pre-fix artifact:** retained M01 re-evaluation R1 workspace (`runs/20261228T184403Z-pingpong-9ceec0/workspace/pingpong`, factory SHA `a0bbe78db08181f44c2cc524843445c4880f2411`), identical protected code to R2/R3.
- **Pre-fix reproduction script/output:** `reproduction/pre_fix_repro.txt` (SHA-256 `sha256:a8eda0616dceb57e3a725f7767eacce81c215d7ef12cd7207cf240bfacf06a6f`), `reproduction/pre_fix_output.txt` (SHA-256 `sha256:b5f00e89e0d69ae13fb637dfcf8c6eeb723e72347d27e3a0ef81e428832074e8`).
- **Post-fix verification:** factory-owned generated runtime tests and targeted mutation tests in `packages/factory/tests/test_m02_remediation.py`; broker-backed test in the same file (`@pytest.mark.docker`).

## Observed pre-fix defects

```text
1 poller_failure: poller_alive= False readiness_ping= OK (unhealthy poller not reflected)
1 poller_failure: new_publish_result= ('EventPublishError', 'event publish timed out', 0.5) thread_alive= False
2 worker_pool: default_anyio_thread_tokens= 40
2 worker_pool: liveness BLOCKED >0.5s while 40 publishes held workers (probe timeout budget 3s)
3 body_limit: 200KB message returned 422 content-type= application/problem+json
3 body_limit: chunked 200KB returned 422
4 readiness: error= RuntimeError elapsed= 0.4 list_topics_calls= [(None, 0.6), ('pingpong.pongs.v1', 0.6)]
5 late_ack: publish_result= {'error': 'EventPublishError'} produced_metric_increments= 0
6 openapi_title: served= 'pingpong API' source_contract= 'PingPong' mismatch= True
```

## Required behavioral cases

### Kafka poller supervision

- **Pre-fix:** injected `poll()` exception terminated the only callback loop; readiness passed because it used separate metadata; a new publish still enqueued and waited the full timeout (`0.5 s` in reproduction) instead of failing promptly.
- **Post-fix enforcement:** `KafkaPublisherAdapter._poll_loop` logs bounded `kafka_poller_failed`, sets unhealthy state, fails pending deliveries promptly, rejects new publishes with reason `publisher_failed`, and makes `is_healthy()` false. App liveness returns 503 when unhealthy; readiness `ping()` fails; pending waiters unblock.
- **Regression node:** `test_kafka_poller_failure_fails_pending_readiness_and_new_publishes`; mutation `poller-failure-unsupervised` fails it.

### Publish concurrency and probe isolation

- **Pre-fix:** all handlers synchronous on default 40-slot AnyIO pool; 40 concurrent blocked publishes blocked `/health/live` past its probe budget; no publish admission bound; publisher-wide waiters queued without bound.
- **Post-fix enforcement:** publish handlers run through `PublishGate` with bounded semaphore, short admission timeout, dedicated executor, permit held until executor task actually finishes (release callback), cancellation-safe `asyncio.shield`; overload returns 503 `overload` promptly; liveness/readiness/metrics are async routes; readiness uses a dedicated one-slot executor and bounded deadline; executor shutdown on lifespan.
- **Regression nodes:** `test_http_liveness_metrics_and_overload_are_bounded_under_publish_load`, `test_readiness_timeout_is_bounded_and_liveness_stays_responsive`; mutation `publish-gate-bypassed` fails; content-blocking eliminated (no synchronous publish/probe on event loop).
- **Not claimed:** replacing sync with async alone was not accepted as sufficient; the fix bounds concurrency and isolates blocking work in a dedicated executor.

### Request size enforcement

- **Pre-fix:** 200 KB JSON and chunked bodies were read and parsed then rejected with 422; no pre-parse byte ceiling; `Content-Length` was not enforced by middleware.
- **Post-fix enforcement:** pure ASGI middleware buffers at most the spec-derived `max_request_body_bytes` (pingpong default includes 6× worst-case escape headroom for maxLength 256 fields), rejects declared oversize before reading, enforces counted bytes for missing/invalid/chunked `Content-Length`, replays accepted body to the app, and returns a 413 `application/problem+json` body without JSON parsing.
- **Regression node:** `test_http_request_size_enforced_before_parsing_including_chunked_and_bad_length` covers oversized, chunked, invalid Content-Length and exact-boundary accepted body; mutation `request-body-limit-disabled` fails.

### Readiness

- **Pre-fix:** missing topic triggered a second topic-scoped metadata request with another full timeout; total could exceed 2 s Compose/3 s Kubernetes budgets; topic-scoped request can create a missing topic when broker auto-creation is enabled.
- **Post-fix enforcement:** `ping(timeout=1.0)` performs one read-only `list_topics(timeout=remaining)` metadata call under a single deadline, validates every configured output topic, topic error, partition error and leader, does not request a missing topic by name, checks poller health, and app runs it off the event loop with a bounded deadline and one-slot admission guard. Compose provisions topics explicitly via `kafka-init` and disables broker auto-creation; Kubernetes docs require explicit topic creation.
- **Regression nodes:** `test_ready_rejects_unusable_output_topic`, `test_ready_uses_one_bounded_metadata_call_without_topic_lookup`, `test_readiness_timeout_is_bounded_and_liveness_stays_responsive`; mutations `readiness-topic-lookup-side-effect`, `readiness-timeout-budget-removed` fail.
- **Multiple topics / missing broker / missing topic / metadata errors / no leaders:** generated test iterates all `OUTPUT_TOPICS` and fake metadata covers missing, metadata error, partition error, leader `-1`, good metadata; Workspace B RCA and factory `test_generated_readiness_and_request_limit_surfaces_cover_multi_topic` cover echo-chain two topics.

### Observability

- **Pre-fix:** late acknowledgement after HTTP timeout did not increment `events_produced_total`; all 503 outcomes logged same event without response `trace_id` or failure reason.
- **Post-fix enforcement:** `record_event_produced` runs in the positive delivery callback (so late acks count once); `EventPublishError.reason` is bounded (`delivery_timeout`, `delivery_error`, `produce_error`, `publisher_failed`, `overload`, `publish_failed`); log includes path, reason and response `trace_id`; `event_publish_failures_total` uses fixed reason allowlist; native Kafka client log records pass endpoint-redaction filter; application logs contain no raw payloads/secrets.
- **Regression nodes:** `test_kafka_publish_counts_late_acknowledgement_in_callback`, `test_http_publish_failure_reason_metric_and_trace_id`, `test_logging_redacts_broker_endpoints`; mutations `late-ack-metric-not-counted`, `publish-failure-reason-dropped`, `logging-endpoint-redaction-disabled` fail. Bounded HTTP labels remain covered by existing `test_http_metric_labels_are_bounded`.

### Residual M01-F05 — real-broker exactly-one verification

- **Pre-fix:** generated `test_contract.py` consumed until first matching record and returned; fake test counted enqueue calls only.
- **Post-fix enforcement:** `_consume_all_matching` uses controlled pre-POST high-watermark offsets per topic partition, unique correlation identity (captured UUID key + run marker), consumes across assigned partitions through a bounded observation window (`OBSERVATION_WINDOW_SECONDS = 1.5`) after first match, validates each record's topic/key/envelope/schema/DoD match, and `_consume_event_groups` asserts exactly one correlated record per group. Neighboring runs are excluded by offsets and unique marker/key. No early success after first match.
- **Proof boundary documented in generated test/architecture:** a finite observation window cannot prove absence of arbitrary future duplicates; it detects duplicates within the window for the controlled correlation identity and offset boundary.
- **Regression nodes:** `test_contract_verifier_rejects_duplicates_wrong_key_wrong_topic_and_delayed_duplicate`, `test_contract_verifier_count_check_mutation_is_detected`, `test_contract_verifier_premature_success_mutation_is_detected`, `test_m02_contract_test_verifier_source_has_observation_window_and_count_assertion`.
- **Real-broker verification (executed):**
  `uv run pytest -q -m docker packages/factory/tests/test_m02_remediation.py::test_real_broker_exactly_one_verifier_and_targeted_mutations -p no:cacheprovider` → **1 passed in 83.34s**. Baseline generated PingPong HTTP contract test and echo-chain consumer/result contract test passed against real Kafka `apache/kafka:4.3.2`; mutations duplicate produce, wrong correlation key, wrong topic and delayed duplicate within window each made the generated verifier fail; a premature-return verifier mutation combined with duplicate produce made the verifier pass (demonstrating sensitivity of the regression to the early-return defect).

## Deterministic synchronization note

Unit/runtime tests synchronize through `threading.Event`/locks and controllable fakes, not arbitrary sleeps as primary synchronization. The generated duplicate verifier uses a bounded time window by definition of the observation contract; the delayed-duplicate mutation uses a `0.3 s` timer inside the mutation to inject a duplicate inside the observation window.
