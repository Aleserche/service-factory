# Before / after comparison — M01 baseline vs remediation re-evaluation

Baseline source: original M01 blind review (`docs/research/m01/SUMMARY.md`, verdicts unchanged). After source: this re-evaluation's blind reviews and acceptance records.

## Headline metrics

| Metric | Before (M01 baseline) | After (remediation re-evaluation) | After detail |
| --- | --- | --- | --- |
| Accepted services | 0/3 | 2/3 | R1 DeepSeek 7.0 Accepted; R3 Hy4 7.2 Accepted; R2 Muse 6.8 Rejected |
| High finding manifestations | 6 | 1 | 1 High finding in R2; the same shared worker-pool risk was reported as Medium in R1/R3 (inter-rater severity disagreement). Critical findings: 0 |
| Mean quality score | 6.33 | 7.00 | R1 7.0, R2 6.8, R3 7.2 (mean 7.000000) |
| Gate pass rate | 3/3 reviewed services | 3/3 reviewed services | All three attempts passed G1-G9; historically the baseline series had 3/11 attempts pass (the 3 reviewed services are the successful subset). |
| Cost per Accepted Service | Unavailable | $0.039389 estimated (generation-only) | All generation attempts incl. failures: $0.078778409 / 2 accepted. Total pipeline CPAS unavailable because independent review monetary cost unavailable (zero-denominator baseline reason: 0 accepted). |

## Confirmed M01 failure classes

Status vocabulary: **Confirmed fixed**, **Reproduced**, **Not observed**, **Not verified**, **New finding**. Absence of a finding in a review does not by itself prove a fix; Confirmed fixed statuses cite generated-artifact evidence and/or deterministic remediation tests in addition to review observations.

| ID | Baseline severity | Failure class | Status | Evidence (live snapshots + deterministic/review evidence) |
| --- | --- | --- | --- | --- |
| M01-F01 | High | `producer-wide-delivery-ack` | **Confirmed fixed** | All three live snapshots contain _Delivery per-record state, a shared poll loop, bounded per-record wait and shutdown-only flush (src/pingpong/adapters/outbound/kafka.py:56-144,173-177); deterministic mutation evidence in remediation VERIFICATION/REPRODUCTION; no reviewer reproduced producer-wide flush. |
| M01-F02 | High | `unbounded-http-metric-cardinality` | **Confirmed fixed** | All three snapshots contain fixed unmatched route label, method allowlist/OTHER and status normalization (src/pingpong/infrastructure/metrics.py:23-26,51-82); reviewers confirm bounded labels; no finding reproduced. |
| M01-F03 | Medium | `readiness-ignores-output-topic` | **Confirmed fixed** | All snapshots validate OUTPUT_TOPICS, topic errors and partition leaders (kafka.py:146-171); reviewers do not report topic-blind readiness. New sibling readiness timeout/poller findings are recorded separately. |
| M01-F04 | Medium | `served-openapi-drifts-from-spec` | **Confirmed fixed** | Canonical OPENAPI_CONTRACT generated and served (infrastructure/openapi.py exists; bootstrap/app.py:27,219-220); reviewers report only Low metadata title drift (PingPong vs pingpong API) and a self-referential test oracle; executable paths/response schemas are no longer FastAPI-derived. Metadata normalization is a documented remediation limitation. |
| M01-F05 | Medium | `delivery-and-contract-tests-too-weak` | **Reproduced (residual)** | Per-record/overlap/delayed callback coverage was added and runs (tests/integration/test_runtime_surfaces.py), but all reviewers still flag that the real-broker test returns on the first matching record and the exactly-one assertion is only on a fake enqueue list (tests/integration/test_contract.py:631-647,758-769; runtime:287-301). |
| M01-F06 | Medium | `example-env-breaks-startup` | **Confirmed fixed** | .env.example has valid defaults; settings uses env_ignore_empty=True; no reviewer finding. |
| M01-F07 | Medium | `kubernetes-prerequisites-undocumented` | **Confirmed fixed** | Generated README documents image placeholder, kafka-connection Secret, topic provisioning and readiness limits; no reviewer finding. |
| M01-F08 | Low | `dod-timeout-ignored` | **Confirmed fixed** | Generated contract test loads tests/fixtures/dod_checks.json and computes timeout_s = max(declared); no reviewer finding. |
| M01-F09 | Low | `unused-consumer-scaffolding` | **Confirmed fixed** | Producer-only snapshots have no production consumer entrypoint/port; remaining consumer text is test support/documentation only; no reviewer finding. |
| M01-F10 | Low | `embedded-dod-definition-drift` | **Confirmed fixed** | DoD fixture is single-source (tests/fixtures/dod_checks.json loaded by contract test); OpenAPI metadata/oracle residual Low is recorded as a new finding; domain/transport representations remain a documented limitation. |
| M01-F11 | Low | `problem-response-drops-headers` | **Confirmed fixed** | Problem helper forwards headers and HTTPException handler pass exc.headers; runtime test test_http_exception_headers_are_preserved present; no reviewer finding. |
| M01-F12 | Low | `unhandled-500-bypasses-metrics` | **Confirmed fixed** | Middleware records status 500 before reraising; runtime test test_http_internal_errors_are_recorded present; no reviewer finding. |
| M01-F13 | Low | `docker-build-context-leaks-dotenv` | **Confirmed fixed** | .dockerignore excludes .env and .env.* while retaining .env.example in all snapshots; no reviewer finding. |

## New findings from independent reviews

| ID | Failure class | Shared origin | Severity by reviewer | Manifestations | Summary |
| --- | --- | --- | --- | ---: | --- |
| NEW-01 | `worker-pool-probe-starvation` | yes | R1:Medium, R2:High, R3:Medium | 3 | Synchronous /ping blocks up to 10s while sync liveness/readiness/metrics handlers share the same FastAPI worker pool; probe timeouts can starve a healthy process. Confirmed in R2 source verification; severity disagreement recorded. |
| NEW-02 | `poller-failure-unsupervised` | yes | R1:Medium, R2:Medium, R3:Medium | 3 | Any exception in Kafka _poll_loop silently exits the only callback poller; readiness checks separate AdminClient metadata and does not detect it; pending/future publishes time out. |
| NEW-03 | `unbounded-request-body-before-parse` | yes | R1:Medium, R2:Medium, R3:Medium | 3 | Field max_length=256 is enforced only after FastAPI parses JSON; no pre-parse byte limit exists in the app/ingress. |
| NEW-04 | `readiness-timeout-budget-and-side-effect` | yes | R1:Medium, R2:Medium, R3:Medium | 3 | Readiness can make two sequential 2s metadata calls (4s budget) while Compose/Kubernetes probe clients time out at 2s/3s; a readiness lookup may create a missing topic on auto-creation brokers. |
| NEW-05 | `late-ack-metric-and-undifferentiated-503-logging` | yes | R1:Medium, R2:Medium, R3:Low | 3 | events_produced_total increments only in the waiting request thread, so a late positive callback after timeout is uncounted; 503 logs collapse enqueue error/delivery error/timeout and omit the response trace_id. |
| NEW-06 | `openapi-metadata-drift-and-self-referential-test` | yes | R1:Low, R2:Low, R3:Low | 3 | Served OpenAPI title is pingpong API rather than PingPong; runtime test compares app.openapi() to the same constant object assigned to the app and not to the source contract. Executable wire shapes match. |
| NEW-07 | `compose-kafka-healthcheck-host-listener` | yes | R3:Medium | 1 | Compose Kafka health command uses localhost:9092 inside the broker container (HOST listener advertising configurable host port); non-default KAFKA_HOST_PORT can break health bootstrap follow-up. |
| NEW-08 | `native-kafka-client-endpoint-logging` | yes | R3:Low | 1 | Architecture docs say broker endpoints are never logged, but librdkafka default logging is not routed through the structlog redaction policy; no credential leak established. |
| NEW-09 | `model-specific-domain-timestamp-semantics` | no | R1:Low, R2:Low | 2 | R1: ponged_at comment implies acknowledgement time but value is sampled before publish. R2: normalize_timestamp accepts broader fromisoformat grammar than RFC3339; no effect on generated live path. |

## Acceptance summary

- Reviewed services: 3; accepted: 2; rejected: 1; acceptance rate among reviewed: 0.6667.
- Acceptance rate among all generation attempts: 2/3 = 0.666667 (all three attempts succeeded and were reviewed; reported separately from reviewed-services rate).

## Research notes

- Absence of a finding in a review does not by itself prove a defect is fixed; Confirmed fixed statuses cite generated-artifact evidence and/or deterministic remediation tests in addition to review observations.
- Single reviewer per service; R2 High vs R1/R3 Medium on identical shared protected code demonstrates inter-rater severity variance; a second-opinion review is a limitation and next-step recommendation.
- Single attempts per model are not statistically significant; comparison with historical sequential runs is not a controlled parallelism benchmark.
