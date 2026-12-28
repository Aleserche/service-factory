# Before / After Comparison

This compares the original M01 generator output with the remediated factory surfaces.
The old services' verdicts are not changed.

| Surface | Before M01 remediation | After remediation |
| --- | --- | --- |
| Kafka publish success | Shared producer `flush(10.0)`; remaining queue count is the request result | Per-record callback completion with bounded wait; shared poll loop; close flushes |
| Kafka timeout | Implicit producer flush timeout; no per-record result | Bounded `delivery_timeout_seconds`; error status + documented ambiguous outcome |
| Kafka readiness | Any metadata lookup succeeds | Configured output topics, topic errors and partition leaders validated |
| HTTP metric route label | Raw request path for unmatched routes | Registered template or fixed `unmatched` |
| HTTP metric method label | Uppercased arbitrary method | Allowlisted methods or `OTHER` |
| Unhandled 500 metrics | Not recorded | Recorded with elapsed time before reraising |
| Served OpenAPI | FastAPI schema from simplified models | Canonical generated OpenAPI served from the spec contract |
| Generated critical tests | One required contract node; positive path only | Contract node + fourteen required factory-owned runtime nodes |
| DoD timeout | Helper default 20s ignored declared timeout | Declared group timeout forwarded |
| DoD definitions | Embedded copy in contract test | Read from rendered protected fixture |
| Consumer surfaces | Always rendered, including no-op entrypoint | Generated only for consumed-event specs |
| Producer-only Kafka adapter | Included consumer class/schema/decoder and consumer metrics | Producer-only surfaces; consumer code only for consumed events |
| `.env.example` | Blank required values could fail startup | Valid defaults; optional secrets commented; empty env ignored |
| Kubernetes README | Placeholder image/Secret unexplained | Image, Secret name/keys, topic/provisioning and readiness scope documented |
| HTTP exception headers | Dropped | Preserved through problem responses |
| Docker context | `.env` not excluded | `.env`/`.env.*` excluded, `.env.example` retained |
| Template version | 0.2.0 | 0.3.0 |
| Ratchet lessons | 21 | 33 (12 new executable lessons) |

## Explicit non-change

- S1/S2/S3 M01 reviews, scores and Rejected verdicts remain unchanged.
- Original archived/live-run artifacts remain unchanged.
- Acceptance threshold remains 7.0 with no Critical/High findings and no unresolved core
  contract violation.
- No new live model calls were made.
