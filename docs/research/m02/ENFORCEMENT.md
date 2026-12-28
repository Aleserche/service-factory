# M02 Enforcement Mapping and Ratchet Updates

All new checks are factory-owned protected runtime/contract tests (protected manifest
prevents builder edits) and required G5 nodes where applicable. No advisory-only lessons
were added. Historical lessons remain; `served-openapi-contract` regression coverage is
strengthened by the actual HTTP response/metadata tests.

| Failure class / finding | Production enforcement symbols | Factory-owned regression nodes | Negative mutation coverage | Ratchet lesson |
| --- | --- | --- | --- | --- |
| NEW-01 worker-pool/probe starvation | `render.sources:http_source`, `runtime_tests_source`, `gates.runner:_FACTORY_CONTRACT_TEST_NODES` | `test_m02_remediation.py::test_generated_m02_runtime_contract_tests_pass`, `::test_generated_m02_targeted_mutations_are_detected`, required nodes check | `publish-gate-bypassed` | `bounded-publish-and-async-probes` |
| NEW-02 unsupervised poller | `render.sources:kafka_source`, `runtime_tests_source`, required G5 nodes | same runtime+mutation tests + `test_kafka_poller_failure_*` node | `poller-failure-unsupervised` | `supervised-kafka-poller` |
| NEW-03 pre-parse body limit | `render.renderer:render_workspace`, `render.spec_surfaces:_request_body_limit_bytes`, `runtime_tests_source`, required G5 nodes | runtime+mutation tests, `test_generated_request_body_limit_has_escaped_field_headroom` | `request-body-limit-disabled` | `pre-parse-request-byte-limit` |
| NEW-04 readiness deadline/side-effect | `render.sources:kafka_source`, `runtime_tests_source`, `render.renderer:render_workspace`, required G5 nodes | runtime+mutation tests, `test_generated_readiness_and_request_limit_surfaces_cover_multi_topic` | `readiness-topic-lookup-side-effect`, `readiness-timeout-budget-removed` | `bounded-readiness-without-topic-creation` |
| NEW-05 late ack metric/log correlation | `render.sources:kafka_source`, `metrics_source`, `runtime_tests_source`, required G5 nodes | runtime+mutation tests capturing log output | `late-ack-metric-not-counted`, `publish-failure-log-correlation-dropped` | `callback-ack-metrics-and-correlated-failures` |
| NEW-06 OpenAPI metadata/self-ref oracle | `render.spec_surfaces`, `render.sources:openapi_source`, `runtime_tests_source` | `test_generated_openapi_metadata_matches_source_contract`, `::test_openapi_metadata_drift_mutation_is_detected`, generated HTTP `/openapi.json` node, existing m01 contract comparison/mutation | metadata drift, `weakened-served-openapi` | existing `served-openapi-contract` (expanded evidence) |
| NEW-07 Compose Kafka healthcheck/provisioning | `render.renderer:render_workspace`, `render.spec_surfaces:build_render_context` | `test_compose_healthcheck_and_topic_provisioning`, `::test_compose_healthcheck_mutation_is_detected` | compose listener mutation | `compose-kafka-internal-healthcheck` |
| NEW-08 native Kafka endpoint logging | `render.renderer:render_workspace`, `runtime_tests_source`, required G5 node | runtime+mutation tests through `configure_logging`, `test_logging_redacts_broker_endpoints` node | `logging-endpoint-redaction-disabled`, `logging-filter-installation-removed` | `kafka-client-log-endpoint-redaction` |
| M01-F05 residual exact-one verifier | `render.sources:integration_tests_source`, `gates.runner:_FACTORY_CONTRACT_TEST_NODES` | verifier duplicate/wrong-key/wrong-topic/delayed tests; count-skip and premature-return mutation tests; source-shape test; real-broker docker test | duplicate produce, wrong key, wrong topic, delayed duplicate, premature success, count check removal | `contract-exactly-one-observation-window` |

## G5 required nodes added

- `test_kafka_poller_failure_fails_pending_readiness_and_new_publishes`
- `test_ready_uses_one_bounded_metadata_call_without_topic_lookup`
- `test_kafka_publish_counts_late_acknowledgement_in_callback`
- `test_http_liveness_metrics_and_overload_are_bounded_under_publish_load`
- `test_http_request_size_enforced_before_parsing_including_chunked_and_bad_length`
- `test_readiness_timeout_is_bounded_and_liveness_stays_responsive`
- `test_publish_gate_cancellation_holds_permit_until_worker_finishes`
- `test_http_publish_failure_reason_metric_and_trace_id`
- `test_logging_redacts_broker_endpoints`

## Ratchet ledger

Added 8 lessons and required IDs in `service_factory/ratchet.py`:
`bounded-publish-and-async-probes`, `supervised-kafka-poller`,
`pre-parse-request-byte-limit`, `bounded-readiness-without-topic-creation`,
`callback-ack-metrics-and-correlated-failures`, `compose-kafka-internal-healthcheck`,
`kafka-client-log-endpoint-redaction`, `contract-exactly-one-observation-window`.
Each check references executable regression nodes covering production enforcement
symbols, held-out fixtures pingpong/echo-chain, boundaries where applicable, and origin
M02. Known limitation recorded in `KNOWN_LIMITATIONS.md` and `FINDINGS_AND_RCA.md`: ratchet
lessons cannot automate model-specific NEW-09 domain quality without generation-prompt
changes explicitly out of scope.
