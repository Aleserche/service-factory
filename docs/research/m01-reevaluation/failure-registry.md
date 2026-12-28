# Failure registry — M01 re-evaluation

- Attempts: 3; failed attempts: 0; all attempts reached terminal `completed` status with G1–G9 pass.
- Failure taxonomy defined: model_failure, harness_failure, generator_failure, specification_failure, verification_failure, infrastructure_failure, provider_failure, resource_contention, unknown.
- No generation failure was recorded; no automatic retry or manual edit occurred.

## Independent review findings (not generation failures)

- `NEW-01` `worker-pool-probe-starvation` — severity by reviewer {'R1': 'Medium', 'R2': 'High', 'R3': 'Medium'}; manifestations 3.
- `NEW-02` `poller-failure-unsupervised` — severity by reviewer {'R1': 'Medium', 'R2': 'Medium', 'R3': 'Medium'}; manifestations 3.
- `NEW-03` `unbounded-request-body-before-parse` — severity by reviewer {'R1': 'Medium', 'R2': 'Medium', 'R3': 'Medium'}; manifestations 3.
- `NEW-04` `readiness-timeout-budget-and-side-effect` — severity by reviewer {'R1': 'Medium', 'R2': 'Medium', 'R3': 'Medium'}; manifestations 3.
- `NEW-05` `late-ack-metric-and-undifferentiated-503-logging` — severity by reviewer {'R1': 'Medium', 'R2': 'Medium', 'R3': 'Low'}; manifestations 3.
- `NEW-06` `openapi-metadata-drift-and-self-referential-test` — severity by reviewer {'R1': 'Low', 'R2': 'Low', 'R3': 'Low'}; manifestations 3.
- `NEW-07` `compose-kafka-healthcheck-host-listener` — severity by reviewer {'R3': 'Medium'}; manifestations 1.
- `NEW-08` `native-kafka-client-endpoint-logging` — severity by reviewer {'R3': 'Low'}; manifestations 1.
- `NEW-09` `model-specific-domain-timestamp-semantics` — severity by reviewer {'R1': 'Low', 'R2': 'Low'}; manifestations 2.
