# Behavioral Reproduction and Mutation Evidence

## Reproduction approach

The repository was already modified by the time this record was authored, so the
original generated service workspaces were not used as runtime test inputs. Instead,
the original defects are represented by precise, executable source mutations of the
current rendered workspace. The defects are the exact old criteria:

1. producer-wide `flush()` success criterion (`remaining > 0`) instead of per-record
   completion;
2. return from publish before the record's callback acknowledgement;
3. shared/foreign delivery state across records;
4. raw request path as a metric label;
5. arbitrary uppercased HTTP method as a label without an allowlist;
6. unhandled HTTP 500 omitted from metrics;
7. topic-blind readiness check;
8. served OpenAPI wiring removed;
9. duplicate record produced for one publish call;
10. callback poller not started;
11. HTTP 202 returned before the publish call completed.

Each mutation is applied to a fresh rendered workspace, then the specific
factory-owned behavioral node is executed. A mutation is detected only when the test
node fails with pytest exit code 1.

## Behavioral scenarios covered by generated runtime tests

### Kafka delivery semantics

- Concurrent publishes through one shared producer.
- Successful acknowledgement of one record while another record remains pending.
- Independence from a foreign record's pending/acknowledged state.
- Delayed acknowledgement: the publish call remains pending before its callback.
- Delivery failure: callback error produces `EventPublishError`.
- Bounded timeout: no acknowledgement yields a bounded error and elapsed deadline.
- Producer lifecycle: callbacks are serviced by the background poll loop; shutdown
  stops the poller and flushes.
- Exactly one record is queued for one publish call.
- HTTP 202 is produced only after the handler's synchronous publish returns; an
  HTTP-level blocking-publisher test holds the publish call open and asserts no
  response task completion before release, plus exactly one publish call and the
  matched route-template metric label.

Ambiguous delivery is documented: after a timeout the broker may still accept the
record, and a client retry creates a new logical event. Exactly-once end-to-end delivery
is explicitly not claimed.

### Metrics cardinality

- Many unique unmatched paths.
- Arbitrary HTTP methods.
- Registered route templates (including the middleware path).
- Fixed unmatched route and `OTHER` method fallback.
- Label-name allowlist (no user identifiers or path fragments).
- Unhandled HTTP 500 recorded before re-raising.

### Other adopted findings

- Topic-aware readiness rejects every configured output topic when missing, errored or
  without a partition leader.
- Served OpenAPI equals the canonical generated contract.
- HTTP exception headers (`Allow`) survive problem mapping.
- Generated `.env.example` can be copied and loaded; blank values fall back to defaults.
- Conditional consumer scaffolding is absent for a producer-only service and present
  for the consumer service.
- DoD timeout is forwarded from the declared fixture and no longer embedded twice.

## Targeted mutation matrix

All cases below are automated in
`packages/factory/tests/test_m01_remediation.py::test_targeted_mutations_are_detected`.

| Mutation | Defect class | Generated node that must fail |
| --- | --- | --- |
| `producer-wide-flush` | M01-F01 / F05 | `test_kafka_publish_waits_for_per_record_ack` |
| `publish-before-acknowledgement` | M01-F01 (HTTP 202 ordering) | `test_kafka_publish_waits_for_per_record_ack` |
| `foreign-record-dependency` | M01-F01 (cross-request coupling) | `test_kafka_publish_isolated_from_foreign_pending_record` |
| `duplicate-record-publish` | M01-F05 (exactly one event) | `test_kafka_publish_creates_exactly_one_record` |
| `callback-poller-not-started` | M01-F01/F05 (producer lifecycle) | `test_kafka_publish_services_callbacks_through_poll_loop` |
| `http-202-before-publish` | M01-F01/F05 (HTTP ordering) | `test_http_response_waits_for_publish_and_publishes_once` |
| `topic-blind-readiness` | M01-F03 | `test_ready_rejects_unusable_output_topic` |
| `raw-route-label` | M01-F02 | `test_http_metric_labels_are_bounded` |
| `unbounded-method-label` | M01-F02 | `test_http_metric_labels_are_bounded` |
| `http-500-missing-from-metrics` | M01-F12 | `test_http_internal_errors_are_recorded` |
| `weakened-served-openapi` | M01-F04 | `test_served_openapi_matches_generated_contract` |

The mutation suite intentionally checks specific failure classes rather than relying on
an aggregate mutation score.

## Factory test evidence

`test_generated_runtime_contract_tests_pass` renders PingPong and echo-chain workspaces,
applies the scripted builder outputs, and runs the generated runtime test module with
the generated `src` on `PYTHONPATH`. `test_required_factory_nodes_exist_in_generated_contract_tests`
prevents a generator change from silently dropping a node required by G5.
