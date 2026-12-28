# Run report: 20261228T184403Z-pingpong-9ceec0

- overall: **pass**
- mode: live
- factory_version: 0.1.0
- created_at: 2026-12-28T18:51:19Z
- service: pingpong (sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8)
- validation: pass (sha256:9c182c0244fc1ef03539e28e95ffbbf34c617fc5e3e151836d438d63fec24b78)
- target: local
- manual_edits: 0

## Approval

- decision: yes
- approver: Al
- decided_at: 2026-12-28T18:45:33Z
- spec_digest: sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8
- plan_digest: sha256:3825e295a7ff4d3e5950e3725c7e9b5c8e8828731039b095b08dd739cf0a3c37
- dod_digest: sha256:a0baa23130bfe29b60a508db36167785828581de87e0af9b2956c9ab5979f595
- template_manifest_digest: sha256:11188390eba026eebc31ee6e70d2accd522f0cae484a293e4d5913469408dd78
- factory_version: 0.1.0

## Gates

| Gate | Name | Status | Required | Exit | Artifacts |
| --- | --- | --- | --- | --- | --- |
| G1 | spec_validated | pass | yes | 0 | artifacts/spec_gate/validation_verdict.json, artifacts/spec_gate/normalized_spec.json |
| G2 | plan_approved | pass | yes | 0 | artifacts/planner/plan.json, artifacts/planner/dod_preview.json, artifacts/human_gate/approval_record.json, artifacts/spec_gate/normalized_spec.json |
| G3 | static_quality | pass | yes | 0 | evidence/attempt-0/G3-static_quality.log |
| G4 | unit_tests | pass | yes | 0 | evidence/attempt-0/G4-unit_tests.log, evidence/attempt-0/G4-unit_tests.xml |
| G5 | integration_tests | pass | yes | 0 | evidence/attempt-0/G5-integration_tests.log, evidence/attempt-0/G5-integration_tests.xml |
| G6 | container_build | pass | yes | 0 | evidence/attempt-0/G6-container_build.log |
| G7 | deploy_ready | pass | yes | 0 | evidence/attempt-0/G7-deploy.log, evidence/attempt-0/G7-ready.log |
| G8 | smoke_e2e | pass | yes | 0 | evidence/attempt-0/G8-smoke.log |
| G9 | observability | pass | yes | 0 | evidence/attempt-0/G9-observability.log |

### G1 spec_validated (pass)

```json
{
  "error_count": 0,
  "matches_spec_digest": true,
  "spec_digest": "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8",
  "verdict_status": "pass"
}
```

### G2 plan_approved (pass)

```json
{
  "approval_decision": "yes",
  "coverage_valid": true,
  "digests_match": true,
  "dod_digest": "sha256:a0baa23130bfe29b60a508db36167785828581de87e0af9b2956c9ab5979f595",
  "dod_preview_valid": true,
  "factory_version": "0.1.0",
  "factory_version_match": true,
  "plan_digest": "sha256:3825e295a7ff4d3e5950e3725c7e9b5c8e8828731039b095b08dd739cf0a3c37",
  "plan_valid": true,
  "spec_digest": "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8",
  "template_manifest_digest": "sha256:11188390eba026eebc31ee6e70d2accd522f0cae484a293e4d5913469408dd78"
}
```

### G3 static_quality (pass)

```json
{
  "cited_files": [],
  "commands": [
    {
      "command": "python -m ruff format --check --no-cache .",
      "exit_code": 0,
      "timed_out": false
    },
    {
      "command": "python -m ruff check --no-cache .",
      "exit_code": 0,
      "timed_out": false
    },
    {
      "command": "python -m ty check src tests",
      "exit_code": 0,
      "timed_out": false
    }
  ],
  "diagnostics": "",
  "input_digest": "sha256:7bed3bfff764933c26c68eecb43272db13c7c51bd72e399e0fdfe20aaf6de510",
  "output_excerpt": "$ python -m ruff format --check --no-cache .\n34 files already formatted\n\n$ python -m ruff check --no-cache .\nAll checks passed!\n\n$ python -m ty check src tests\nAll checks passed!\n"
}
```

### G4 unit_tests (pass)

```json
{
  "cited_files": [],
  "contract_schema_tests": 3,
  "diagnostics": [],
  "errors": 0,
  "failed": 0,
  "http_tests": 0,
  "input_digest": "sha256:677ca48495d69034ce10c441d9f60d1297240168d10780ce72f12586c77f945b",
  "junit": "evidence/attempt-0/G4-unit_tests.xml",
  "kafka_tests": 0,
  "output_excerpt": ".........................................................                [100%]\n57 passed in 0.09s\n",
  "parse_ok": true,
  "passed": 57,
  "skipped": 0,
  "tests": 57,
  "timed_out": false
}
```

### G5 integration_tests (pass)

```json
{
  "cited_files": [],
  "contract_schema_tests": 3,
  "contract_test_nodes": [
    "tests.integration.test_contract::test_http_kafka_event_contract_schema",
    "tests.integration.test_runtime_surfaces::test_env_example_loads_without_blank_validation_failure",
    "tests.integration.test_runtime_surfaces::test_http_exception_headers_are_preserved",
    "tests.integration.test_runtime_surfaces::test_http_internal_errors_are_recorded",
    "tests.integration.test_runtime_surfaces::test_http_metric_labels_are_bounded",
    "tests.integration.test_runtime_surfaces::test_http_response_waits_for_publish_and_publishes_once",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_close_flushes_and_stops_poller",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_creates_exactly_one_record",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_isolated_from_foreign_pending_record",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_reports_delivery_failure",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_services_callbacks_through_poll_loop",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_times_out_with_bounded_deadline",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_waits_for_per_record_ack",
    "tests.integration.test_runtime_surfaces::test_ready_rejects_unusable_output_topic",
    "tests.integration.test_runtime_surfaces::test_served_openapi_matches_generated_contract"
  ],
  "diagnostics": null,
  "errors": 0,
  "failed": 0,
  "http_tests": 6,
  "input_digest": "sha256:b202dbfaa6720a6ef8965c3291feaead3d633761c52c518821e6565d9c1c21b6",
  "junit": "evidence/attempt-0/G5-integration_tests.xml",
  "kafka_tests": 8,
  "output_excerpt": "................                                                         [100%]\n16 passed in 9.80s\n%3|1798483855.250|FAIL|rdkafka#producer-5| [thrd:127.0.0.1:38701/bootstrap]: 127.0.0.1:38701/bootstrap: Connect to ipv4#127.0.0.1:38701 failed: Connection refused (after 0ms in state CONNECT)\n%3|1798483855.301|FAIL|rdkafka#producer-5| [thrd:127.0.0.1:38701/bootstrap]: 127.0.0.1:38701/bootstrap: Connect to ipv4#127.0.0.1:38701 failed: Connection refused (after 0ms in state CONNECT)\n",
  "parse_ok": true,
  "passed": 16,
  "skipped": 0,
  "tests": 16,
  "timed_out": false
}
```

### G6 container_build (pass)

```json
{
  "build_ok": true,
  "command": "docker build --tag pingpong:factory-0639419c33d6 --iidfile /runs/20261228T184403Z-pingpong-9ceec0/evidence/attempt-0/image.iid /runs/20261228T184403Z-pingpong-9ceec0/workspace/pingpong",
  "image_digest": "sha256:2a0a7495cb3a1a3459eca645318f76fb984542a86ef33611a483ea9d2a365ff5",
  "image_tag": "pingpong:factory-0639419c33d6",
  "timed_out": false
}
```

### G7 deploy_ready (pass)

```json
{
  "api_ready": true,
  "consumer_ready": true,
  "containers": [
    {
      "health": "healthy",
      "service": "api",
      "state": "running"
    },
    {
      "health": "healthy",
      "service": "kafka",
      "state": "running"
    }
  ],
  "deploy_ok": true,
  "healthy": true,
  "ready_ok": true,
  "target_kind": "local",
  "timed_out": false
}
```

### G8 smoke_e2e (pass)

```json
{
  "all_passed": true,
  "checks": [
    {
      "check_id": "ping-accepted",
      "check_type": "http_smoke",
      "facts": {
        "captures": {
          "ping_id": "48228cae-c4cf-4d81-904c-09357f379604"
        },
        "expected_status": 202,
        "fields": {
          "status": "accepted"
        },
        "method": "POST",
        "path": "/ping",
        "status_code": 202
      },
      "passed": true
    },
    {
      "check_id": "pong-emitted",
      "check_type": "kafka_event",
      "facts": {
        "envelope_sha256": "sha256:0eb2a8dde370bac122d790d7fcd2ebeacabb829e24ee65d9a1d16160d3ee24e6",
        "event": "pong",
        "key": "48228cae-c4cf-4d81-904c-09357f379604",
        "matched": {
          "data.message": "ping sf-20261228T184403Z-pingpong-9ceec0",
          "data.ping_id": "48228cae-c4cf-4d81-904c-09357f379604"
        },
        "observed_event_type": "pong",
        "observed_key": "48228cae-c4cf-4d81-904c-09357f379604",
        "topic": "pingpong.pongs.v1"
      },
      "passed": true
    }
  ],
  "http_smoke_checks": 1,
  "kafka_event_checks": 1,
  "passed_checks": 2,
  "run_marker": "sf-20261228T184403Z-pingpong-9ceec0",
  "target_kind": "local"
}
```

### G9 observability (pass)

```json
{
  "dashboard_invalid_selectors": [],
  "dashboard_missing_series": [],
  "dashboard_queries": [
    "events_produced_total",
    "http_request_duration_seconds_bucket",
    "http_requests_total"
  ],
  "dashboard_valid": true,
  "missing_series": [],
  "observed_series": [
    "events_produced_created",
    "events_produced_total",
    "http_request_duration_seconds_bucket",
    "http_request_duration_seconds_count",
    "http_request_duration_seconds_created",
    "http_request_duration_seconds_sum",
    "http_requests_created",
    "http_requests_total"
  ],
  "required_series": [
    {
      "labels": {
        "method": "POST",
        "route": "/ping",
        "service": "pingpong",
        "status": "202"
      },
      "name": "http_requests_total"
    },
    {
      "labels": {
        "method": "POST",
        "route": "/ping",
        "service": "pingpong"
      },
      "name": "http_request_duration_seconds_count"
    },
    {
      "labels": {
        "event": "pong",
        "service": "pingpong",
        "topic": "pingpong.pongs.v1"
      },
      "name": "events_produced_total"
    }
  ],
  "required_series_present": true,
  "target_kind": "local"
}
```

## Manual edits

0 manual edits: every canonical source file matches factory-attributed writes.

## Metrics

- per-run summary: [metrics.json](metrics.json)
- Prometheus textfile snapshot: [metrics.prom](metrics.prom)
- metric families: factory_harness_checkpoint_resumes_total, factory_harness_checkpoints_total, factory_harness_context_budget_utilization, factory_harness_context_compactions_total, factory_harness_context_selection_events_total, factory_harness_context_tokens, factory_harness_duplicate_suppressions_total, factory_harness_fault_injections_total, factory_harness_human_gate_decisions_total, factory_harness_human_gate_pause_duration_seconds, factory_harness_limit_hits_total, factory_harness_model_call_duration_seconds, factory_harness_model_calls_total, factory_harness_model_errors_total, factory_harness_model_schema_retries_total, factory_harness_model_tokens_total, factory_harness_pending_reconciliations_total, factory_harness_repair_attempts_total, factory_harness_run_duration_seconds, factory_harness_runs_total, factory_harness_stage_duration_seconds, factory_harness_stage_runs_total, factory_harness_tool_call_duration_seconds, factory_harness_tool_calls_total

```json
{
  "factory_harness_checkpoint_resumes_total": {
    "samples": [
      {
        "labels": {
          "stage": "builder"
        },
        "name": "factory_harness_checkpoint_resumes_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "dod_report"
        },
        "name": "factory_harness_checkpoint_resumes_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "human_gate"
        },
        "name": "factory_harness_checkpoint_resumes_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "planner"
        },
        "name": "factory_harness_checkpoint_resumes_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "release_verify"
        },
        "name": "factory_harness_checkpoint_resumes_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate"
        },
        "name": "factory_harness_checkpoint_resumes_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_checkpoint_resumes_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_checkpoints_total": {
    "samples": [
      {
        "labels": {
          "stage": "builder"
        },
        "name": "factory_harness_checkpoints_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "dod_report"
        },
        "name": "factory_harness_checkpoints_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "human_gate"
        },
        "name": "factory_harness_checkpoints_total",
        "value": 2.0
      },
      {
        "labels": {
          "stage": "planner"
        },
        "name": "factory_harness_checkpoints_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "release_verify"
        },
        "name": "factory_harness_checkpoints_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "spec_gate"
        },
        "name": "factory_harness_checkpoints_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_checkpoints_total",
        "value": 1.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_context_budget_utilization": {
    "samples": [
      {
        "labels": {
          "stage": "builder"
        },
        "name": "factory_harness_context_budget_utilization",
        "value": 0.015381
      },
      {
        "labels": {
          "stage": "planner"
        },
        "name": "factory_harness_context_budget_utilization",
        "value": 0.011433333333333334
      },
      {
        "labels": {
          "stage": "spec_gate"
        },
        "name": "factory_harness_context_budget_utilization",
        "value": 0.023625
      },
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_context_budget_utilization",
        "value": 0.0
      }
    ],
    "type": "gauge"
  },
  "factory_harness_context_compactions_total": {
    "samples": [
      {
        "labels": {
          "stage": "builder"
        },
        "name": "factory_harness_context_compactions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "planner"
        },
        "name": "factory_harness_context_compactions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate"
        },
        "name": "factory_harness_context_compactions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_context_compactions_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_context_selection_events_total": {
    "samples": [
      {
        "labels": {
          "stage": "builder"
        },
        "name": "factory_harness_context_selection_events_total",
        "value": 22.0
      },
      {
        "labels": {
          "stage": "planner"
        },
        "name": "factory_harness_context_selection_events_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "spec_gate"
        },
        "name": "factory_harness_context_selection_events_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_context_selection_events_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_context_tokens": {
    "samples": [
      {
        "labels": {
          "kind": "available",
          "stage": "builder"
        },
        "name": "factory_harness_context_tokens",
        "value": 3000000.0
      },
      {
        "labels": {
          "kind": "available",
          "stage": "planner"
        },
        "name": "factory_harness_context_tokens",
        "value": 60000.0
      },
      {
        "labels": {
          "kind": "available",
          "stage": "spec_gate"
        },
        "name": "factory_harness_context_tokens",
        "value": 40000.0
      },
      {
        "labels": {
          "kind": "available",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_context_tokens",
        "value": 0.0
      },
      {
        "labels": {
          "kind": "other",
          "stage": "builder"
        },
        "name": "factory_harness_context_tokens",
        "value": 0.0
      },
      {
        "labels": {
          "kind": "other",
          "stage": "planner"
        },
        "name": "factory_harness_context_tokens",
        "value": 0.0
      },
      {
        "labels": {
          "kind": "other",
          "stage": "spec_gate"
        },
        "name": "factory_harness_context_tokens",
        "value": 0.0
      },
      {
        "labels": {
          "kind": "other",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_context_tokens",
        "value": 0.0
      },
      {
        "labels": {
          "kind": "selected",
          "stage": "builder"
        },
        "name": "factory_harness_context_tokens",
        "value": 46143.0
      },
      {
        "labels": {
          "kind": "selected",
          "stage": "planner"
        },
        "name": "factory_harness_context_tokens",
        "value": 686.0
      },
      {
        "labels": {
          "kind": "selected",
          "stage": "spec_gate"
        },
        "name": "factory_harness_context_tokens",
        "value": 945.0
      },
      {
        "labels": {
          "kind": "selected",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_context_tokens",
        "value": 0.0
      }
    ],
    "type": "gauge"
  },
  "factory_harness_duplicate_suppressions_total": {
    "samples": [
      {
        "labels": {
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_duplicate_suppressions_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_fault_injections_total": {
    "samples": [
      {
        "labels": {
          "fault": "crash_after_commit",
          "stage": "builder"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "crash_after_commit",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "crash_after_side_effect",
          "stage": "builder"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "crash_after_side_effect",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "crash_before_execute",
          "stage": "builder"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "crash_before_execute",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "duplicate_response",
          "stage": "builder"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "duplicate_response",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "other",
          "stage": "builder"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "other",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "transient_failure",
          "stage": "builder"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      },
      {
        "labels": {
          "fault": "transient_failure",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_fault_injections_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_human_gate_decisions_total": {
    "samples": [
      {
        "labels": {
          "decision": "no"
        },
        "name": "factory_harness_human_gate_decisions_total",
        "value": 0.0
      },
      {
        "labels": {
          "decision": "yes"
        },
        "name": "factory_harness_human_gate_decisions_total",
        "value": 1.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_human_gate_pause_duration_seconds": {
    "samples": [
      {
        "labels": {},
        "name": "factory_harness_human_gate_pause_duration_seconds",
        "value": 65.0
      }
    ],
    "type": "gauge"
  },
  "factory_harness_limit_hits_total": {
    "samples": [
      {
        "labels": {
          "limit": "cost"
        },
        "name": "factory_harness_limit_hits_total",
        "value": 0.0
      },
      {
        "labels": {
          "limit": "iterations"
        },
        "name": "factory_harness_limit_hits_total",
        "value": 0.0
      },
      {
        "labels": {
          "limit": "other"
        },
        "name": "factory_harness_limit_hits_total",
        "value": 0.0
      },
      {
        "labels": {
          "limit": "repair_attempts"
        },
        "name": "factory_harness_limit_hits_total",
        "value": 0.0
      },
      {
        "labels": {
          "limit": "schema_retries"
        },
        "name": "factory_harness_limit_hits_total",
        "value": 0.0
      },
      {
        "labels": {
          "limit": "tokens"
        },
        "name": "factory_harness_limit_hits_total",
        "value": 0.0
      },
      {
        "labels": {
          "limit": "tool_calls"
        },
        "name": "factory_harness_limit_hits_total",
        "value": 0.0
      },
      {
        "labels": {
          "limit": "wall_clock"
        },
        "name": "factory_harness_limit_hits_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_model_call_duration_seconds": {
    "samples": [
      {
        "labels": {
          "adapter": "opencode",
          "le": "+Inf",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "+Inf",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "+Inf",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "+Inf",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.005",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.005",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.005",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.005",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.01",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.01",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.01",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.01",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.025",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.025",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.025",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.025",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.05",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.05",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.05",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.05",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.075",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.075",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.075",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.075",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.1",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.1",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.1",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.1",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.25",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.25",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.25",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.25",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.5",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.5",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.5",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.5",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.75",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.75",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.75",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "0.75",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "1.0",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "1.0",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "1.0",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "1.0",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "10.0",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 12.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "10.0",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "10.0",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "10.0",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "2.5",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 2.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "2.5",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "2.5",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "2.5",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "5.0",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 6.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "5.0",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "5.0",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "5.0",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "7.5",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 8.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "7.5",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "7.5",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "le": "7.5",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_count",
        "value": 22.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_count",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "stage": "builder"
        },
        "name": "factory_harness_model_call_duration_seconds_sum",
        "value": 306.1797606770124
      },
      {
        "labels": {
          "adapter": "opencode",
          "stage": "planner"
        },
        "name": "factory_harness_model_call_duration_seconds_sum",
        "value": 4.332714675998432
      },
      {
        "labels": {
          "adapter": "opencode",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_call_duration_seconds_sum",
        "value": 20.56890610900882
      },
      {
        "labels": {
          "adapter": "opencode",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_call_duration_seconds_sum",
        "value": 0.0
      }
    ],
    "type": "histogram"
  },
  "factory_harness_model_calls_total": {
    "samples": [
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "cached",
          "stage": "builder"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "cached",
          "stage": "planner"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "cached",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "cached",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "error",
          "stage": "builder"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "error",
          "stage": "planner"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "error",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "error",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "invalid",
          "stage": "builder"
        },
        "name": "factory_harness_model_calls_total",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "invalid",
          "stage": "planner"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "invalid",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "invalid",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "other",
          "stage": "builder"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "other",
          "stage": "planner"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "other",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "other",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "success",
          "stage": "builder"
        },
        "name": "factory_harness_model_calls_total",
        "value": 21.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "success",
          "stage": "planner"
        },
        "name": "factory_harness_model_calls_total",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "success",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_calls_total",
        "value": 1.0
      },
      {
        "labels": {
          "adapter": "opencode",
          "outcome": "success",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_calls_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_model_errors_total": {
    "samples": [
      {
        "labels": {
          "stage": "builder",
          "status": "adapter_error"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "status": "model_output_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "status": "model_unavailable"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "status": "other"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "status": "plan_coverage_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "status": "semantic_review_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "planner",
          "status": "adapter_error"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "planner",
          "status": "model_output_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "planner",
          "status": "model_unavailable"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "planner",
          "status": "other"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "planner",
          "status": "plan_coverage_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "planner",
          "status": "semantic_review_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate",
          "status": "adapter_error"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate",
          "status": "model_output_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate",
          "status": "model_unavailable"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate",
          "status": "other"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate",
          "status": "plan_coverage_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate",
          "status": "semantic_review_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "status": "adapter_error"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "status": "model_output_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "status": "model_unavailable"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "status": "other"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "status": "plan_coverage_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "status": "semantic_review_invalid"
        },
        "name": "factory_harness_model_errors_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_model_schema_retries_total": {
    "samples": [
      {
        "labels": {
          "stage": "builder"
        },
        "name": "factory_harness_model_schema_retries_total",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "planner"
        },
        "name": "factory_harness_model_schema_retries_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_schema_retries_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_schema_retries_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_model_tokens_total": {
    "samples": [
      {
        "labels": {
          "direction": "input",
          "stage": "builder"
        },
        "name": "factory_harness_model_tokens_total",
        "value": 731932.0
      },
      {
        "labels": {
          "direction": "input",
          "stage": "planner"
        },
        "name": "factory_harness_model_tokens_total",
        "value": 3937.0
      },
      {
        "labels": {
          "direction": "input",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_tokens_total",
        "value": 1395.0
      },
      {
        "labels": {
          "direction": "input",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_tokens_total",
        "value": 0.0
      },
      {
        "labels": {
          "direction": "output",
          "stage": "builder"
        },
        "name": "factory_harness_model_tokens_total",
        "value": 54663.0
      },
      {
        "labels": {
          "direction": "output",
          "stage": "planner"
        },
        "name": "factory_harness_model_tokens_total",
        "value": 505.0
      },
      {
        "labels": {
          "direction": "output",
          "stage": "spec_gate"
        },
        "name": "factory_harness_model_tokens_total",
        "value": 3469.0
      },
      {
        "labels": {
          "direction": "output",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_model_tokens_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_pending_reconciliations_total": {
    "samples": [
      {
        "labels": {
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_pending_reconciliations_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_repair_attempts_total": {
    "samples": [
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_repair_attempts_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_run_duration_seconds": {
    "samples": [
      {
        "labels": {
          "le": "+Inf",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.005",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "mode": "live"
        },
        "name": "factory_harness_run_duration_seconds_sum",
        "value": 368.3126678069966
      }
    ],
    "type": "histogram"
  },
  "factory_harness_runs_total": {
    "samples": [
      {
        "labels": {
          "mode": "live",
          "outcome": "completed"
        },
        "name": "factory_harness_runs_total",
        "value": 1.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_stage_duration_seconds": {
    "samples": [
      {
        "labels": {
          "le": "+Inf",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "builder"
        },
        "name": "factory_harness_stage_duration_seconds_sum",
        "value": 307.58045659899653
      },
      {
        "labels": {
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_duration_seconds_sum",
        "value": 0.10232416000508238
      },
      {
        "labels": {
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_duration_seconds_sum",
        "value": 0.018297706003068015
      },
      {
        "labels": {
          "stage": "planner"
        },
        "name": "factory_harness_stage_duration_seconds_sum",
        "value": 4.368975099991076
      },
      {
        "labels": {
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_duration_seconds_sum",
        "value": 23.614421003992902
      },
      {
        "labels": {
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_duration_seconds_sum",
        "value": 20.638805252005113
      },
      {
        "labels": {
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_duration_seconds_sum",
        "value": 11.557076826997218
      }
    ],
    "type": "histogram"
  },
  "factory_harness_stage_runs_total": {
    "samples": [
      {
        "labels": {
          "outcome": "pass",
          "stage": "builder"
        },
        "name": "factory_harness_stage_runs_total",
        "value": 1.0
      },
      {
        "labels": {
          "outcome": "pass",
          "stage": "dod_report"
        },
        "name": "factory_harness_stage_runs_total",
        "value": 1.0
      },
      {
        "labels": {
          "outcome": "pass",
          "stage": "human_gate"
        },
        "name": "factory_harness_stage_runs_total",
        "value": 1.0
      },
      {
        "labels": {
          "outcome": "pass",
          "stage": "planner"
        },
        "name": "factory_harness_stage_runs_total",
        "value": 1.0
      },
      {
        "labels": {
          "outcome": "pass",
          "stage": "release_verify"
        },
        "name": "factory_harness_stage_runs_total",
        "value": 1.0
      },
      {
        "labels": {
          "outcome": "pass",
          "stage": "spec_gate"
        },
        "name": "factory_harness_stage_runs_total",
        "value": 1.0
      },
      {
        "labels": {
          "outcome": "pass",
          "stage": "verifier_repair"
        },
        "name": "factory_harness_stage_runs_total",
        "value": 1.0
      }
    ],
    "type": "counter"
  },
  "factory_harness_tool_call_duration_seconds": {
    "samples": [
      {
        "labels": {
          "le": "+Inf",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "+Inf",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.005",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.01",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.025",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.05",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.075",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.1",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.25",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.5",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "0.75",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "1.0",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "10.0",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "2.5",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "5.0",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 1.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 5.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 22.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 14.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "le": "7.5",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_bucket",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 1.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 5.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 22.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 14.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_count",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.010984503998770379
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.08940771300694905
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.32813370594521984
      },
      {
        "labels": {
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.19682194900815375
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.0
      },
      {
        "labels": {
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_call_duration_seconds_sum",
        "value": 0.0
      }
    ],
    "type": "histogram"
  },
  "factory_harness_tool_calls_total": {
    "samples": [
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "duplicate",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "error",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "other",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "rejected",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "builder",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 1.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "builder",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 5.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "builder",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "builder",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 22.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "builder",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 14.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "verifier_repair",
          "tool": "finish_stage"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "verifier_repair",
          "tool": "list_files"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "verifier_repair",
          "tool": "other"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "verifier_repair",
          "tool": "read_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      },
      {
        "labels": {
          "outcome": "success",
          "stage": "verifier_repair",
          "tool": "write_file"
        },
        "name": "factory_harness_tool_calls_total",
        "value": 0.0
      }
    ],
    "type": "counter"
  }
}
```

## Limits

```json
{
  "max_cost_usd": 0.0,
  "max_iterations": 120,
  "max_repair_attempts": 5,
  "max_schema_retries": 2,
  "max_tokens": 7000000,
  "max_tool_calls": 400,
  "max_wall_clock_s": 5400.0,
  "model_call_timeout_s": 480.0,
  "smoke_timeout_s": 60.0,
  "stages": {
    "builder": {
      "max_calls": 60,
      "max_tokens": 3000000,
      "max_tool_calls": 200,
      "max_wall_clock_s": 2400.0,
      "wait_exempt": false
    },
    "dod_report": {
      "max_calls": null,
      "max_tokens": null,
      "max_tool_calls": null,
      "max_wall_clock_s": 30.0,
      "wait_exempt": false
    },
    "human_gate": {
      "max_calls": null,
      "max_tokens": null,
      "max_tool_calls": null,
      "max_wall_clock_s": null,
      "wait_exempt": true
    },
    "planner": {
      "max_calls": 6,
      "max_tokens": 60000,
      "max_tool_calls": null,
      "max_wall_clock_s": 300.0,
      "wait_exempt": false
    },
    "release_verify": {
      "max_calls": null,
      "max_tokens": null,
      "max_tool_calls": null,
      "max_wall_clock_s": 900.0,
      "wait_exempt": false
    },
    "spec_gate": {
      "max_calls": 5,
      "max_tokens": 40000,
      "max_tool_calls": null,
      "max_wall_clock_s": 300.0,
      "wait_exempt": false
    },
    "verifier_repair": {
      "max_calls": 50,
      "max_tokens": 2500000,
      "max_tool_calls": 160,
      "max_wall_clock_s": 3000.0,
      "wait_exempt": false
    }
  },
  "tool_timeout_s": 120.0
}
```
