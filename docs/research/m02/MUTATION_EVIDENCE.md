# M02 Mutation Evidence

Mutations are applied deterministically to freshly rendered workspaces; each test runs
the specific generated behavioral regression node and requires exit 1 (defect detected).
No production code or historical workspace is mutated in place.

## Runtime/factory mutations (`test_m02_remediation.py`)

| Mutation | Defect reintroduced | Regression node detected |
| --- | --- | --- |
| `publish-gate-bypassed` | blocking publish runs on event loop / no bounded gate | `test_http_liveness_metrics_and_overload_are_bounded_under_publish_load` |
| `poller-failure-unsupervised` | poll exception silently exits loop, no pending/healthy propagation | `test_kafka_poller_failure_fails_pending_readiness_and_new_publishes` |
| `request-body-limit-disabled` | unbounded pre-parse body | `test_http_request_size_enforced_before_parsing_including_chunked_and_bad_length` |
| `readiness-topic-lookup-side-effect` | second topic-scoped metadata lookup | `test_ready_uses_one_bounded_metadata_call_without_topic_lookup` |
| `readiness-timeout-budget-removed` | unbounded readiness wait | `test_readiness_timeout_is_bounded_and_liveness_stays_responsive` |
| `late-ack-metric-not-counted` | late callback omission | `test_kafka_publish_counts_late_acknowledgement_in_callback` |
| `publish-failure-log-correlation-dropped` | 503 log loses reason and trace correlation | `test_http_publish_failure_reason_metric_and_trace_id` (captures log output) |
| `logging-filter-installation-removed` | configured root handlers no longer redact native Kafka records | `test_logging_redacts_broker_endpoints` via `configure_logging` |
| `logging-endpoint-redaction-disabled` | native endpoint leak | `test_logging_redacts_broker_endpoints` |

Plus existing M01 mutations updated for new code and still detected (per-record wait,
producer-wide flush, foreign record, duplicate enqueue, poller not started, early 202,
topic-blind readiness, raw route/method labels, dropped 500 metric, weakened served
OpenAPI).

## OpenAPI / Compose / verifier mutations

- OpenAPI metadata drift (`PingPong` → `pingpong API`, `EchoChain` → `echo-chain API`)
  fails `test_generated_openapi_metadata_matches_source_contract`/mutation helper.
- Compose healthcheck reverted to `localhost:9092` fails
  `test_compose_healthcheck_mutation_is_detected`.
- Verifier count-skip (`len == 1` → `len >= 1`) accepts duplicates →
  `test_contract_verifier_count_check_mutation_is_detected` proves sensitivity.
- Verifier premature return after first matching record accepts duplicates →
  `test_contract_verifier_premature_success_mutation_is_detected`.

## Real-broker M01-F05 mutation run (executed)

`uv run pytest -q -m docker packages/factory/tests/test_m02_remediation.py::test_real_broker_exactly_one_verifier_and_targeted_mutations -p no:cacheprovider` → **1 passed in 83.34s** against `apache/kafka:4.3.2` (final rerun includes echo-chain consumer contract node).

- Baseline generated PingPong HTTP contract test passed; echo-chain `test_consumer_kafka_event_contract_schema` also passed against the real broker.
- Duplicate produce → verifier failed (exit 1).
- Wrong correlation key → verifier failed.
- Wrong topic → verifier failed.
- Delayed duplicate within observation window → verifier failed.
- Premature return after first record + duplicate produce → verifier erroneously passed (exit 0), proving the regression distinguishes the early-success defect.

No mutation-based evidence was extrapolated from source inspection alone; all listed
mutations executed through the factory test harness.
