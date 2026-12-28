# Enforcement Mapping

| Finding / failure class | Mechanism | Production/enforcement symbols | Factory-owned tests | Mutation sensitivity |
| --- | --- | --- | --- | --- |
| F01 `producer-wide-delivery-ack` | Deterministic generation + behavioral contract test + ratchet | `service_factory.render.sources:kafka_source`, `runtime_tests_source`, `gates.runner:_FACTORY_CONTRACT_TEST_NODES` | `test_m01_remediation.py::test_generated_runtime_contract_tests_pass`, `test_targeted_mutations_are_detected`; generated `test_kafka_publish_*` nodes | producer-wide flush, early return before ack, shared foreign record |
| F02 `unbounded-http-metric-cardinality` | Deterministic generation + behavioral contract test + ratchet | `render.sources:metrics_source`, `runtime_tests_source`; generated `normalize_*` and middleware | generated `test_http_metric_labels_are_bounded`; mutation harness | raw route label, unbounded method label |
| F03 `readiness-ignores-output-topic` | Deterministic generation + behavioral contract test + ratchet | `render.sources:kafka_source`, `runtime_tests_source` | generated `test_ready_rejects_unusable_output_topic`; mutation harness | topic-blind readiness |
| F04 `served-openapi-drifts-from-spec` | Deterministic generation + schema validation + behavioral contract test + ratchet | `render.sources:openapi_source`, `render.spec_surfaces:build_render_context`, `runtime_tests_source` | generated `test_served_openapi_matches_generated_contract`; factory raw-spec comparison | weakened served OpenAPI wiring |
| F05 `delivery-and-contract-tests-too-weak` | Factory-owned behavioral contract tests + G5 required nodes | `gates.runner:_FACTORY_CONTRACT_TEST_NODES`, `runtime_tests_source` | all generated runtime nodes are required by G5; factory tests run them both fixtures | all listed mutations |
| F06 `example-env-breaks-startup` | Deterministic template + behavioral contract test + ratchet | `.env.example.j2`, `settings.py.j2`, `runtime_tests_source` | generated env test; factory structural test | n/a (test fails if example loses valid defaults or empty handling) |
| F07 `kubernetes-prerequisites-undocumented` | Documentation template + structural test + ratchet | `render.renderer:render_workspace` | `test_generated_operability_docs_cover_kubernetes_inputs` | n/a (structural regression) |
| F08 `dod-timeout-ignored` | Deterministic generated oracle + structural/behavior test | `render.sources:integration_tests_source` | `test_generated_contract_test_reads_dod_fixture_and_declared_timeout`; contract test timeout assertion | n/a (oracle assertion) |
| F09 `unused-consumer-scaffolding` | Conditional deterministic generation + structural test | `render.renderer:render_workspace`, `render.sources:kafka_source`, `metrics_source` | `test_consumer_scaffolding_is_conditional` | n/a (surface presence assertion) |
| F10 `embedded-dod-definition-drift` | Deterministic single rendered fixture + test | `render.sources:integration_tests_source` | fixture-loading assertion; generated contract test reads fixture | n/a (source-shape assertion) |
| F11 `problem-response-drops-headers` | Deterministic handler + behavioral contract test | app template, `runtime_tests_source` | generated `test_http_exception_headers_are_preserved` | n/a (behavioral node) |
| F12 `unhandled-500-bypasses-metrics` | Deterministic middleware + behavioral contract test + ratchet | app template, `runtime_tests_source` | generated `test_http_internal_errors_are_recorded`; mutation harness | removal of exceptional-path recording |
| F13 `docker-build-context-leaks-dotenv` | Deterministic template + structural test + ratchet | `.dockerignore.j2`, `render.renderer:render_workspace` | `test_env_example_is_usable_and_private_env_is_ignored_by_docker` | n/a (ignore-file assertion) |

## Architecture boundaries preserved

- Harness still does not import `service_factory`; existing import-linter contract
  remains green.
- Generated protected files remain protected; only writable globs are unchanged.
- Gate subprocess environment allowlisting, gate-room isolation, approval digests,
  evidence durability and reuse identity are untouched.
- No generated service workspace is modified by the remediation.
- Service-agnostic checks remain: no service-name branches or fixture terms in factory
  source/templates.

## Why these are executable rather than advisory

- Runtime behavior is asserted by generated tests that execute against the actual
  generated modules with deterministic fakes, not by string-presence checks alone.
- The nodes are listed in `_FACTORY_CONTRACT_TEST_NODES`; G5 requires every one to
  appear as a passed JUnit node. Missing/skipped nodes fail the gate.
- Targeted mutations reintroduce each original defect in a rendered workspace and
  require the generated behavioral node to fail, proving the regression tests detect
  reversion rather than merely documenting intent.
- Ratchet lessons reference production symbols and passing non-Docker test nodes;
  `make ratchet` executes them.
