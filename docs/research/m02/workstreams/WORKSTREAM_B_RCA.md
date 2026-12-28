# Workstream B — Shared Findings RCA (M02)

- **Date:** 2026-12-28
- **Scope:** Independent-review findings from the M01 parallel live re-evaluation (R1, R2, R3), deduplicated by root cause: `NEW-01`…`NEW-09` plus residual `M01-F05`.
- **Inputs:** `docs/research/m01-reevaluation/reviews/{R1,R2,R3}.md`, `failure-registry.md`, `acceptance-records.md`, `before-after.md`, `LIMITATIONS.md`, the M01 remediation documents, and the retained workspaces under `runs/20261228T184403Z-pingpong-{9ceec0,210c82,60924b}/workspace/pingpong`.
- **Non-mutating work:** No historical run evidence, acceptance record, generated workspace, or production factory code was modified. All checks below were read-only source inspection, hashing, or isolated Python probes.

---

## 1. Workspace integrity and shared protected component verification

### 1.1 All three retained workspaces carry the same protected code

Verified with two independent methods:

1. Compared `.factory/protected_manifest.json` across all three workspaces: all **40** protected entries have identical paths and `sha256` values.
2. Recomputed `sha256sum` for every protected file in each workspace and compared it to the manifest and across workspaces: **all 120 file digests (40 files × 3 workspaces) matched**.

The only differences between the three workspaces are under the writable globs declared by the manifest (`src/pingpong/domain/**`, `src/pingpong/application/use_cases/**`, `tests/unit/**`). This is expected: the accepted snapshot digests in `acceptance-records.md` differ because the writable model-authored files differ; they do not indicate protected generator differences.

**Combined digest methods used in this document**

- **Per-file digest:** `sha256sum <workspace>/<path>` over the raw file bytes. These values equal the `sha256` entries in `.factory/protected_manifest.json`.
- **Protected-set digest:** SHA-256 over the sorted lines `<file sha256>  <relative path>\n` for all 40 protected files. Result identical in R1, R2, R3:
  `sha256:44dd4ece93bcb21bf359762a8fc6b098010472392646041d0f1df08caafbd8fa`
- **RCA relevant-subset digest:** same construction over the 17 protected files cited in this RCA (`http.py`, `kafka.py`, `bootstrap/app.py`, `metrics.py`, `logging.py`, `openapi.py`, `entrypoints/api.py`, `application/contracts.py`, `compose.yaml`, `deployment.yaml`, `service.yaml`, `docs/architecture.md`, `README.md`, `tests/integration/{test_contract.py,test_runtime_surfaces.py,conftest.py}`, `tests/fixtures/dod_checks.json`):
  `sha256:ee39fbfb20b9b31589728f3d50559bb89b1da0f5330afac7185a273c522372de`
- **Manifest file digest:** `sha256:1b0b44c050e047d5b596b33c7924c7e983706dd83d38c3a82fa487062e3be4ff` in all three workspaces.

### 1.2 Relevant protected file digests (identical in all three workspaces)

| Generated protected file | sha256 |
| --- | --- |
| `src/pingpong/adapters/inbound/http.py` | `ded373d8697f957d4d5162054fc7f753d21f65a46da77772b3d6bc58c2ba15a5` |
| `src/pingpong/adapters/outbound/kafka.py` | `8f32d6cd3527edceafedb747cf8912b0710a499c0586f198bf5dda542027b01e` |
| `src/pingpong/bootstrap/app.py` | `61f30234a7120abcb11550cb2bfd455d465e2a7e7e6c8e37fe05b4a0a11e9192` |
| `src/pingpong/entrypoints/api.py` | `8ba44c99d59bb6b442c26eaaf3b02b6dd681ef82ab3d2be924daf18d9374284d` |
| `src/pingpong/application/contracts.py` | `69b50dc03640471b99771bad881b0157b9c1bcdb3a5f206387b8317b7a6891cc` |
| `src/pingpong/infrastructure/metrics.py` | `b75bd82c87ef7ef455e32d03841cba1aa03d4f1b5e4efeca0ac16e9776a4b8ba` |
| `src/pingpong/infrastructure/logging.py` | `9679313b404da820e28db94a188ccbf66dc66a90b7d22514d8b6502fe43d437a` |
| `src/pingpong/infrastructure/openapi.py` | `2bf30d01c968a31683a570a2104ea35be07bee9b03d6d16d68e44dcb5be68300` |
| `compose.yaml` | `1fcac354837ccf32427ad92771ee1b1975034c9e379a551b53339ae2c3186f80` |
| `deploy/k8s/deployment.yaml` | `5abcefc0704680ab969c1a9e93fb10ccb654957095e2cfce8d13252a9810bd48` |
| `deploy/k8s/service.yaml` | `244a3621861d14f7376db8613a5989629533cf2e657350081732d04a0c000846` |
| `docs/architecture.md` | `4c04397f6915e136f912a6d9dfca15596e23424a51b6fb880166338c84a35856` |
| `README.md` | `e480f60a4b606e96dd10ebfe279476f624e1e766898d58a09f1e65f82a5a4239` |
| `tests/integration/test_contract.py` | `71c9ae41499914c8bb8f45cd5a80f46de78257c0cd9a1e1e7e1890fab939b118` |
| `tests/integration/test_runtime_surfaces.py` | `a1989d3da92ed44b810d0bd721d7cdb775817bd1d644d9301793620a53d71780` |
| `tests/integration/conftest.py` | `22925e996044f1290219ebc5a1c1fc8a1fc162cde63f36c8fafa0e9e6c189fb0` |
| `tests/fixtures/dod_checks.json` | `bbc204b59e71ea3b00d2d4e9fcfa8bd09441957aa04f1098808ae293f9433e53` |

Model-writable (non-protected) files differ per model and are identified explicitly under `NEW-09`: R1 `domain/ping.py` = `688b8b16b57b70bd7a5612fd4eea747bef610edaebbfc4ada66f72f77387caef`, R2 `domain/entities.py` = `2b0b964c85d94abc7df44c431a4c4699947b21efbb71b4fe3d58071cace10953`.

**Consequence:** `NEW-01` through `NEW-08`, and residual `M01-F05`, are **factory/generator-level defects in protected files or protected tests/templates**, shared by all three runs. `NEW-09` is **not shared**: it comprises two distinct model-written domain defects (R1 and R2 respectively); R3's writable domain code does not exhibit either finding.

---

## 2. Findings registry summary

| ID | Failure class | Severity by reviewers | Shared? | Verification status | Owning layer |
| --- | --- | --- | --- | --- | --- |
| `NEW-01` | `worker-pool-probe-starvation` | R1 Medium, R2 **High**, R3 Medium | Yes, all 3 | **Confirmed by source/framework** (`anyio` default thread limiter = 40); not load-tested live | Factory generator: inbound HTTP route, bootstrap health/metrics routes, deployment probes |
| `NEW-02` | `poller-failure-unsupervised` | Medium, Medium, Medium | Yes, all 3 | **Confirmed by source**; no failure-state/recovery path | Factory generator: Kafka adapter `_poll_loop`, readiness bridge |
| `NEW-03` | `unbounded-request-body-before-parse` | Medium, Medium, Medium | Yes, all 3 | **Confirmed by source/config**; no size guard in app/entrypoint/manifests | Factory generator: app middleware/ASGI stack, HTTP contract |
| `NEW-04` | `readiness-timeout-budget-and-side-effect` | Medium, Medium, Medium | Yes, all 3 | **Confirmed by source/config**; side effect acknowledged in generated docs | Factory generator: Kafka `ping()`, Compose/Kubernetes readiness wiring, docs |
| `NEW-05` | `late-ack-metric-and-undifferentiated-503-logging` | R1 Medium, R2 Medium, R3 Low | Yes, all 3 | **Confirmed by source** (two related reporting defects) | Factory generator: Kafka callback/metric, bootstrap problem handler/logging |
| `NEW-06` | `openapi-metadata-drift-and-self-referential-test` | Low, Low, Low | Yes, all 3 | **Confirmed by source/fixture comparison** (wire schemas match; metadata/ oracle drift) | Factory spec normalization + `openapi_source` + app template + contract tests |
| `NEW-07` | `compose-kafka-healthcheck-host-listener` | R3 Medium only | Yes (compose protected) | **NOT reproduced; contradicted by retained G7 evidence** (all three live runs used non-default random `KAFKA_HOST_PORT` and Kafka was healthy) | Compose template; claim unproven |
| `NEW-08` | `native-kafka-client-endpoint-logging` | R3 Low only | Yes, all 3 | **Confirmed dynamically** (librdkafka native stderr logs endpoint; bypasses structlog/redaction) | Factory generator: Kafka client config + logging config + architecture docs |
| `NEW-09` | `model-specific-domain-timestamp-semantics` | R1 Low, R2 Low (distinct defects) | **No** (model-specific) | **09a confirmed in R1 source; 09b confirmed by executing R2 parser** | Model-written domain/use-case (writable) |
| `M01-F05` (residual) | `delivery-and-contract-tests-too-weak` | Original Medium; R1/R2/R3 Medium | Yes, all 3 | **Confirmed by source** (broker test returns on first match; fake count only) | Factory generated contract test + verifier oracle |

---

## 3. Detailed root-cause analyses

### NEW-01 — Worker-pool / probe starvation and unbounded publish concurrency

- **ID:** `NEW-01` (`worker-pool-probe-starvation`)
- **Severity by reviewers:** R1 **Medium**, R2 **High**, R3 **Medium** (max = High). The severity split is on byte-identical protected code; it is an inter-rater classification limitation, not a code difference. `R2.md:68` records primary verification of the High finding.
- **Evidence file:line:**
  - `src/pingpong/adapters/inbound/http.py:31-35` — `def accept_ping(...)` is a synchronous FastAPI route; it calls the use case, which blocks in the publisher.
  - `src/pingpong/adapters/outbound/kafka.py:77` — default `delivery_timeout_seconds=10.0`; `kafka.py:140-143` — request thread blocks in `delivery.done.wait(self._delivery_timeout_seconds)`.
  - `src/pingpong/bootstrap/app.py:159-178` — `liveness`, `readiness`, and `metrics` are all synchronous `def` routes on the same application/threadpool as `/ping`.
  - `deploy/k8s/deployment.yaml:40-55` — readiness and liveness `timeoutSeconds: 3`; `liveness` period 15 s, failureThreshold 3; readiness period 10 s.
  - `compose.yaml:15-25` — API healthcheck runs `/health/ready` with `urllib` timeout 2 s (Compose `timeout: 3s`).
  - `reviews/R1.md:21`, `reviews/R2.md:20`, `reviews/R3.md:21`.
  - Framework check performed: installed FastAPI 0.168.5 / Starlette 1.11.2; `anyio.to_thread.current_default_thread_limiter().total_tokens == 40`. Sync FastAPI handlers execute in that shared default thread limiter.
- **Root cause:** All request/health/metrics routes are synchronous and share the framework's default worker pool. `POST /ping` can occupy a worker for up to the 10-second delivery deadline while blocked on the broker. There is no separate, bounded Kafka publish admission budget, and no reservation of worker capacity for probes/scrapes. Under a Kafka stall plus enough concurrent publishes to occupy the default pool, liveness/readiness/metrics handlers queue behind publishes. A 3-second probe timeout then fires even though the event loop/process is alive; Kubernetes can restart a live pod or remove a replica from service, prolonging the outage. Per-record callback isolation (`NEW-01` context from M01 remediation) isolates delivery outcomes but not worker capacity.
- **Affected artifacts:** `src/pingpong/adapters/inbound/http.py`, `src/pingpong/adapters/outbound/kafka.py`, `src/pingpong/bootstrap/app.py`, `deploy/k8s/deployment.yaml`, `compose.yaml`, `tests/integration/test_runtime_surfaces.py`.
- **Shared component digest:** `kafka.py` `sha256:8f32d6cd3527edceafedb747cf8912b0710a499c0586f198bf5dda542027b01e`; `http.py` `sha256:ded373d8697f957d4d5162054fc7f753d21f65a46da77772b3d6bc58c2ba15a5`; `app.py` `sha256:61f30234a7120abcb11550cb2bfd455d465e2a7e7e6c8e37fe05b4a0a11e9192`; `deployment.yaml` `sha256:5abcefc0704680ab969c1a9e93fb10ccb654957095e2cfce8d13252a9810bd48`; `compose.yaml` `sha256:1fcac354837ccf32427ad92771ee1b1975034c9e379a551b53339ae2c3186f80`. (All identical in R1/R2/R3; set digest `sha256:ee39fbfb...`.)
- **Origin:** Shared protected golden-path generator output (`packages/factory/src/service_factory/render/sources.py` `runtime`/`kafka_source`; `templates/.../bootstrap/app.py.j2`; `deployment.yaml.j2`; `compose.yaml.j2`).
- **Owning layer:** Factory deterministic generation of synchronous route wiring + health probes + deployment probe budgets. Not model-specific.
- **Preconditions:** Sustained concurrent publish traffic (or just enough to consume the default worker limiter) while Kafka is slow/unavailable, OR readiness work itself contributes blocking metadata waits; Kubernetes/Compose probe budgets (3 s / 2 s) shorter than queued publish waits (10 s). A single idle publish or healthy broker does not trigger it.
- **Gate escape:** G3/G4 are static/unit only. G5 runtime surface tests use a `_RecordingPublisher`/fake producer with immediate callbacks and one request at a time; no concurrency, probe-latency, or stalled-publish test exists. G7/G8 exercise one healthy broker path and no probe-under-load check. G9 checks metric presence, not handler latency. Reviewers caught it by code reading; R2's High confirmation was source-derived, not a live outage reproduction.
- **Proposed remediation (root-cause-targeted, with traps noted):**
  1. Make **liveness** an `async def` handler that performs no blocking work and does not await a Kafka-dependent operation; it must complete on the event loop even when all publish/Kafka capacity is occupied.
  2. Make **metrics** handler lightweight on the event loop (or ensure it does not use the publish/Kafka executor).
  3. Make **readiness** async at the route layer, but do **not** call the blocking `AdminClient.list_topics()` directly on the event loop. Run the bounded metadata check in a **separate bounded executor** (or an async Kafka client) isolated from the publish executor, with a single overall deadline (`NEW-04`).
  4. Bound publish concurrency with a dedicated, **bounded** capacity (semaphore/queue/threadpool) separate from health capacity. On saturation, reject promptly with the documented 503 problem shape (bounded admission deadline; do not accumulate unbounded waiters). If `POST /ping` remains sync, move Kafka waiting off the shared default limiter (dedicated executor); if converted to async, use a dedicated executor/awaitable bridge — `async def` alone is **not** a fix if it still performs blocking calls on the event loop or uses the shared default limiter.
  5. Ensure worker/executor shutdown and waiters are bounded; preserve per-record acknowledgement semantics and timeout behavior.
  6. Add probe isolation tests that hold publish capacity full and assert liveness/readiness/metrics remain responsive within probe budgets; assert overload returns fast 503 rather than queuing.
- **Executable enforcement:** New generated runtime-surface tests (or a factory-owned test module) using a controllable blocking publisher/fake Kafka to fill publish capacity and measure `/health/live`, `/health/ready` with a stub/fast readiness publisher, and `/metrics` response times; assert overload 503. Add nodes to `gates/runner.py:_FACTORY_CONTRACT_TEST_NODES` so G5 requires them. Add factory mutation test that removes the concurrency bound or reverts liveness to a blocking/sync handler and require the new generated test to fail. Add a ratchet lesson (e.g. `bounded-publish-and-probe-isolation`) referencing the generator symbols and test nodes.
- **Regression requirements:** For both PingPong and EchoChain renders: liveness responds while publish capacity is saturated; probes/scrapes are not starved by stalled publishes; saturating publish capacity yields bounded fast rejection (503) with no unbounded waiter accumulation; existing ordering/per-record/timeout tests remain green; graceful close still works; no busy-wait/thread leak; severity classification should receive the second-opinion review already requested in M01 limitations.
- **Applicability beyond PingPong:** Every generated HTTP service with synchronous/blocking Kafka publish (and any service using sync FastAPI routes for health/metrics alongside blocking I/O). EchoChain has the same generated route/health pattern. Consumer-only services need an analogous check if they expose metrics on a shared worker pool. This is a generator-wide availability issue.

---

### NEW-02 — Unsupervised Kafka delivery-poller failure

- **ID:** `NEW-02` (`poller-failure-unsupervised`)
- **Severity by reviewers:** R1 Medium, R2 Medium, R3 Medium.
- **Evidence file:line:**
  - `src/pingpong/adapters/outbound/kafka.py:104-115` — poller thread creation (`_poller` daemon) and `_poll_loop`; `except Exception: return` at `:114-115` silently terminates the only callback poller.
  - `kafka.py:128-144` — `on_delivery` completes `_Delivery`; `_publish` enqueues then waits up to 10 s (`:140-141`) regardless of poller state.
  - `kafka.py:146-171` — `ping()`/readiness uses a separate `AdminClient` metadata path and never checks poller liveness.
  - `src/pingpong/bootstrap/app.py:163-174` — readiness only calls `publisher.ping()`; no publisher health check.
  - `tests/integration/test_runtime_surfaces.py:304-316` — poller happy-path test only; no injected `poll()` exception.
  - `reviews/R1.md:20`, `reviews/R2.md:21`, `reviews/R3.md:20`.
- **Root cause:** `_poll_loop` catches any exception from `self._producer.poll(0.05)` and simply returns. No failure flag/event, sanitized log, waiter notification, readiness signal, or supervised restart exists. Pending and future publishes enqueue records and wait the full delivery timeout because callbacks can no longer be dispatched; the broker may still accept the record while HTTP returns timeout 503. Readiness remains healthy because it uses an independent admin metadata client. There is no automatic recovery; only process restart restores polling. `close()` (`kafka.py:173-177`) joins the poller and flushes, but does not detect or recover an already-dead poller.
- **Affected artifacts:** `src/pingpong/adapters/outbound/kafka.py` (`_poll_loop`, `_publish`, `ping`, `close`), `src/pingpong/bootstrap/app.py` health wiring, `tests/integration/test_runtime_surfaces.py`, observability/metrics/docs surfaces.
- **Shared component digest:** `kafka.py` `sha256:8f32d6cd3527edceafedb747cf8912b0710a499c0586f198bf5dda542027b01e`; `app.py` `sha256:61f30234a7120abcb11550cb2bfd455d465e2a7e7e6c8e37fe05b4a0a11e9192`. Identical in R1/R2/R3.
- **Origin:** Shared protected golden-path generator (`render.sources:kafka_source` lines 464-469 for `_poll_loop`; `templates/.../bootstrap/app.py.j2` readiness).
- **Owning layer:** Factory generator / generated Kafka outbound adapter and bootstrap health composition.
- **Preconditions:** Any exception escaping `Producer.poll()` in the delivery thread (library/protocol/callback error or any future code path raising), while admin metadata remains available. The process continues serving and reporting ready.
- **Gate escape:** G5 runtime tests never make `FakeProducer.poll()` raise; no test asserts pending waiter release, readiness transition, or recovery. G7/G8 exercise only healthy broker; G9 checks metric series presence, not poller health. Reviewers found it by source inspection.
- **Proposed remediation:**
  1. Supervise the poller: record a lock-protected failure state/category when `poll()` raises; emit one bounded, sanitized diagnostic (no raw broker secrets/endpoint strings; see `NEW-08`).
  2. On failure, atomically mark the publisher unhealthy, fail pending `_Delivery` waiters promptly (do not leave them waiting 10 s), and reject new publishes promptly with a distinguishable `EventPublishError` reason (`NEW-05`) so HTTP returns 503 without enqueuing further records.
  3. Expose health/readiness state from the publisher (e.g. `ready()`/`healthy()`), and have `/health/ready` return 503 when the poller is dead, in addition to metadata/topic checks.
  4. Explicit recovery: either a supervised, bounded producer/poller restart (safe only if the old producer state is discarded/recreated) or a controlled process exit/restart path via orchestrator after logging/readiness failure. Do not silently continue forever; do not use liveness-unconditional restart storms without a threshold/controlled design.
  5. Ensure shutdown handles an already-failed poller idempotently.
  6. Tests: inject a `poll()` exception; assert pending publish fails promptly (not full timeout), subsequent publish fails fast, readiness returns 503, a bounded sanitized failure is logged, and the recovery/restart decision is observable/tested.
- **Executable enforcement:** Generated runtime test(s) for `poll()` failure (pending release, fast rejection, readiness 503, induced recovery/restart behavior) added to `_FACTORY_CONTRACT_TEST_NODES`; factory mutation removing failure tracking / restoring silent return must fail; ratchet lesson `poller-failure-supervised`; factory structural test that generated Kafka source tracks poller failure state.
- **Regression requirements:** Normal per-record ordering/isolation/timeout/shutdown tests remain green; injected poll exception cannot leave a request hanging for the full 10 s; readiness reflects failure; no raw exception/endpoint leakage in logs; recovery/restart path tested deterministically with fakes; applies to both fixtures.
- **Applicability beyond PingPong:** Every generated Kafka producer service (PingPong, EchoChain, synthetic consumer+producer renders). Any service with a background callback/poll thread feeding request waiters has the same supervision requirement; consumer loops should be reviewed for analogous fatal-loop handling.

---

### NEW-03 — No pre-parse HTTP request byte limit (and unbounded validation detail)

- **ID:** `NEW-03` (`unbounded-request-body-before-parse`)
- **Severity by reviewers:** R1 Medium, R2 Medium, R3 Medium.
- **Evidence file:line:**
  - `src/pingpong/adapters/inbound/http.py:14-17` — `message: str = Field(..., min_length=1, max_length=256)` applies to parsed/decoded characters, not bytes read from HTTP.
  - `http.py:31-35` — FastAPI route consumes a Pydantic model after framework body read/JSON decode.
  - `src/pingpong/bootstrap/app.py:73-90` — validation handler constructs a response entry for every reported error (`errors = [...]`) with no cap; `:191-198` HTTP middleware calls `call_next` without any body byte budget.
  - `src/pingpong/entrypoints/api.py:13-18` — `uvicorn.run(...)` has no request-size limit.
  - `deploy/k8s/service.yaml:13-17` / `compose.yaml:5-6` — direct exposure to pod/API port; no proxy/ingress limit supplied.
  - `reviews/R1.md:22`, `reviews/R2.md:22`, `reviews/R3.md:22`.
  - `tests/integration/test_runtime_surfaces.py:479-548` — no oversized/streamed body test.
- **Root cause:** FastAPI/Starlette reads and parses the entire request body (and JSON-decodes it) before Pydantic enforces `max_length=256` on `message`. There is no `Content-Length` check or streaming ASGI receive counter, and no ingress limit in the provided deployment path. Oversized/chunked bodies can consume memory and CPU before validation rejects them. Error responses can also be amplified by many invalid/extra fields (`extra="forbid"` yields one error per extra field), and the current handler has no cap on validation error entries. `max_length` counts Python characters/code points, not UTF-8 bytes (a valid 256-character message can be >256 bytes; a fully JSON-escaped valid message can be ~3 KB or more depending on surrogate escapes), so the byte budget must reserve room for a fully escaped valid message.
- **Affected artifacts:** `src/pingpong/adapters/inbound/http.py`, `src/pingpong/bootstrap/app.py` (middleware, validation handler), `src/pingpong/entrypoints/api.py`, `deploy/k8s/service.yaml`, `compose.yaml`, OpenAPI/problem surface, tests.
- **Shared component digest:** `http.py` `sha256:ded373d8697f957d4d5162054fc7f753d21f65a46da77772b3d6bc58c2ba15a5`; `app.py` `sha256:61f30234a7120abcb11550cb2bfd455d465e2a7e7e6c8e37fe05b4a0a11e9192`; `entrypoints/api.py` `sha256:8ba44c99d59bb6b442c26eaaf3b02b6dd681ef82ab3d2be924daf18d9374284d`; `service.yaml` `sha256:244a3621861d14f7376db8613a5989629533cf2e657350081732d04a0c000846`. Identical in R1/R2/R3.
- **Origin:** Shared protected golden-path generator (`templates/.../src/__package__/bootstrap/app.py.j2`, `render.sources:http_source`, `entrypoints/api.py`).
- **Owning layer:** Factory generated HTTP/ASGI stack and deployment/exposure defaults (plus contract documentation for the size-limit response).
- **Preconditions:** Any client able to reach the API endpoint — no authentication/ingress cap is provided by the supplied manifests; a malicious, buggy, or misconfigured client sends a large or streamed body; or sends an object with very many extra keys.
- **Gate escape:** G5 tests only small valid `{}`/smoke bodies and one valid request; no boundary/oversized/chunked/error-amplification test. G3/G4 static/unit only. G7/G8 normal traffic; no proxy/ingress-size assertion. G9 unaffected. Reviewer source review caught it.
- **Proposed remediation:**
  1. Add a **raw ASGI middleware before FastAPI/Pydantic parsing** that rejects oversized bodies with a documented problem response (413 `application/problem+json`, stable code/trace id) before buffering/parsing:
     - If `Content-Length` is present and exceeds `MAX_REQUEST_BYTES`, reject immediately without reading the body.
     - For chunked/streamed bodies without a length (or with understated length), wrap the ASGI `receive` callable, count `http.request` body bytes as they arrive, and abort/reject once the cumulative count exceeds the budget — do not simply call `await request.body()` first (that would defeat the purpose).
     - Ensure the response can be sent cleanly outside the inner app/validation path and that connections are closed/handled safely; consider rejecting conflicting/invalid Content-Length/Transfer-Encoding patterns.
  2. Choose a documented byte budget with room for a valid fully JSON-escaped message. Derive it per service from contract schema constraints in the generator (e.g. maximum string `maxLength` × worst-case JSON escape expansion + envelope/whitespace headroom), not a single hardcoded PingPong-only constant: PingPong max 256 can require about 3 KB if every character is surrogate-pair escaped; EchoChain max 512 needs proportionally more. Test the budget boundary explicitly.
  3. Cap validation error details (e.g. first N errors + truncated marker) and avoid echoing user input paths/values; keep bounded `loc`/`msg`/`type` shape.
  4. Document the size-limit response in the HTTP contract/OpenAPI if a 413 response is added (source spec currently declares 202/422/503; contract extension must be deliberate and generated consistently) and update service docs.
  5. Tests: exactly-at-limit valid multibyte/escaped message accepted; over-limit with Content-Length rejected before handler/publisher invocation (spy); chunked oversized rejected bounded; many extra fields returns capped error details; normal 422 still matches schema; no memory blowup.
- **Executable enforcement:** Generated runtime test(s) with ASGI request and a spy publisher verifying oversized body never reaches handler/parser; streamed body test; error-cap test; mutation removing/weakening the byte guard must fail; factory test asserts middleware exists in rendered app and derives/declares budget; ratchet lesson e.g. `request-byte-budget-before-parse`; flavor both PingPong and EchoChain (different `maxLength`).
- **Regression requirements:** Valid requests at all contract boundaries (including multibyte and fully escaped 256/512-character messages) remain accepted; oversized requests get deterministic documented rejection; validation schema/status behavior for normal invalid requests unchanged; no raw input echoed; handler/publisher not called on rejected oversized bodies; tests in G5 required nodes.
- **Applicability beyond PingPong:** All generated HTTP services (`http_api` capability), especially those exposed via Kubernetes Service or direct Compose port without a proxy limit. Budget must scale with per-service contract constraints (`EchoChain` maxLength 512). Raw ASGI/body limits may also be complemented by deployment ingress limits, but those do not replace the direct-server guard.

---

### NEW-04 — Readiness deadline exceeds probe budgets and can trigger topic creation side effects

- **ID:** `NEW-04` (`readiness-timeout-budget-and-side-effect`)
- **Severity by reviewers:** R1 Medium, R2 Medium, R3 Medium.
- **Evidence file:line:**
  - `src/pingpong/adapters/outbound/kafka.py:146-171` — `ping(timeout=2.0)`: first `list_topics(timeout=2.0)` at `:148`; if output topic absent, a second `list_topics(topic=topic, timeout=timeout)` at `:156`; worst-case two sequential 2 s calls (~4 s plus overhead).
  - `src/pingpong/bootstrap/app.py:163-174` — readiness calls `ping()` with no overall deadline.
  - `compose.yaml:15-25` — API healthcheck urllib timeout 2 s (Compose timeout 3 s); `compose.yaml:44` sets `KAFKA_AUTO_CREATE_TOPICS_ENABLE: "true"`.
  - `deploy/k8s/deployment.yaml:40-47` — readiness `timeoutSeconds: 3`; no topic-provisioning manifest in `deploy/k8s`.
  - `README.md:65-70` and `docs/architecture.md:38` explicitly state topic-scoped readiness metadata may provision a missing output topic when broker auto-creation is enabled.
  - `tests/integration/test_runtime_surfaces.py:348-382` — fake AdminClient returns immediately and only checks metadata outcomes; no timing budget or side-effect assertion.
  - `reviews/R1.md:23`, `reviews/R2.md:23`, `reviews/R3.md:23`.
- **Root cause:** The readiness check performs up to two sequential blocking metadata requests, each with an independent 2-second timeout, so its total runtime can exceed both caller budgets (Compose 2 s client/3 s timeout; Kubernetes 3 s probe timeout). On a missing output topic it issues a topic-scoped metadata request against a broker that may have auto-creation enabled, so readiness can **mutate broker state** (create topics) and depends on the broker's auto-create default. The supplied Compose sets auto-create true, and the supplied Kubernetes manifests/docs do not provision the topic explicitly. The generated docs candidly acknowledge this side effect, confirming it is intentional-but-undesirable generated behavior rather than a reviewer inference.
- **Affected artifacts:** `src/pingpong/adapters/outbound/kafka.py` (`ping`), `src/pingpong/bootstrap/app.py` readiness, `compose.yaml`, `deploy/k8s/deployment.yaml` (and any provisioning manifest/job), `README.md`, `docs/architecture.md`, `tests/integration/test_runtime_surfaces.py`.
- **Shared component digest:** `kafka.py` `sha256:8f32d6cd3527edceafedb747cf8912b0710a499c0586f198bf5dda542027b01e`; `app.py` `sha256:61f30234a7120abcb11550cb2bfd455d465e2a7e7e6c8e37fe05b4a0a11e9192`; `compose.yaml` `sha256:1fcac354837ccf32427ad92771ee1b1975034c9e379a551b53339ae2c3186f80`; `deployment.yaml` `sha256:5abcefc0704680ab969c1a9e93fb10ccb654957095e2cfce8d13252a9810bd48`; `architecture.md` `sha256:4c04397f6915e136f912a6d9dfca15596e23424a51b6fb880166338c84a35856`. Identical in R1/R2/R3.
- **Origin:** Shared protected golden-path generator (`render.sources:kafka_source` ping implementation; Compose/Kubernetes templates; generated docs).
- **Owning layer:** Factory generated readiness adapter + deployment templates/provisioning + documentation.
- **Preconditions:** Cold/slow broker metadata (startup or recovery), or missing output topic (with auto-create enabled or disabled); readiness probe called with tighter HTTP client/probe timeout than the sequential metadata budget; broker auto-create settings. Compose's Kafka health dependency and local fast broker in G7 masked the timeout.
- **Gate escape:** G7/G8 run against a fast local broker with topic auto-created/available; no slow metadata simulation, no probe-timeout measurement, no assertion that readiness is read-only, and no auto-create-disabled test. G5 readiness fake returns immediately and does not measure elapsed deadline or assert no second/topic-scoped lookup. Reviewers identified it from source/config.
- **Proposed remediation:**
  1. Enforce one **overall readiness deadline** smaller than the tightest caller budget (Compose command allows 2 s; Kubernetes 3 s — choose an explicit total budget such as ~1.5 s with safety margin and make it configurable/consistent), measured with a monotonic clock. Pass only the remaining time to any metadata call; if time is exhausted or the topic is absent, fail readiness immediately rather than starting another full 2 s request. Keep response overhead inside the budget.
  2. Make readiness **read-only**: verify the output topic exists with usable partition leaders using metadata already returned (or a read-only metadata/describe operation with auto-create disabled); do not issue a topic-scoped metadata request that causes broker topic creation. If the topic is missing, report not-ready so explicit provisioning/operator action handles it.
  3. **Provision the output topic explicitly** in both deployment paths: Compose init/one-shot service (e.g. create topic with Kafka CLI before API starts, ordered by `depends_on` completion/health) and Kubernetes Job/init container or documented pre-rollout provisioning manifest; set Compose `KAFKA_AUTO_CREATE_TOPICS_ENABLE: "false"` to prove readiness does not rely on auto-creation; update README/architecture docs to remove “readiness may create the topic” and document explicit prerequisite/provisioning.
  4. Integrate poller health into readiness (`NEW-02`) without adding blocking work outside the deadline.
  5. Tests: fake AdminClient with controlled delays asserts total `ping()` duration ≤ budget and each call gets remaining timeout; missing-topic case fails without issuing a topic-scoped/auto-creating lookup; auto-create-disabled deployment test (G7/Compose) still becomes ready after explicit provisioning; test topic with topic error, no partitions, failed partition error, leader `-1`, missing leader still rejected; docs/template assertions.
- **Executable enforcement:** Generated runtime timing/side-effect test with fake admin client (`time.monotonic`); structural factory test asserting explicit topic-provisioning surface and `KAFKA_AUTO_CREATE_TOPICS_ENABLE: "false"` in rendered Compose/Kubernetes docs/manifest; G7 live path with auto-create disabled and pre-provisioned topic; mutation restoring sequential independent timeouts or topic-scoped readiness lookup must fail; ratchet lesson `readiness-deadline-and-read-only-topic-check`; add required node(s).
- **Regression requirements:** Readiness remains accurate for missing topic, topic metadata error, missing partitions, leader `-1`; total latency bounded below Compose 2 s client and Kubernetes 3 s; no broker mutation from readiness; explicit provisioning succeeds in Compose/K8s; existing readiness nodes and behavior preserved; both fixtures; consumer-only services remain unaffected or analogous.
- **Applicability beyond PingPong:** Every generated Kafka-producing service (`PingPong`, `EchoChain`, synthetic producer renders), and any service with readiness doing sequential network calls on the request handler budget. Kubernetes/Compose templates are shared across all generated services; message/topic names and event counts vary, so readiness must iterate all `OUTPUT_TOPICS` within the single deadline.

---

### NEW-05 — Late-acknowledgement metric undercount and undifferentiated, uncorrelated 503 diagnostics

- **ID:** `NEW-05` (`late-ack-metric-and-undifferentiated-503-logging`) — one finding ID with two concrete reporting defects in the same publish-outcome path.
- **Severity by reviewers:** R1 Medium, R2 Medium, R3 Low (max = Medium).
- **Evidence file:line:**
  - `src/pingpong/adapters/outbound/kafka.py:128-144` — `on_delivery` at `:128-129` only calls `delivery.complete(err)`; `produce` failure raises `EventPublishError` at `:138-139`; timeout raises at `:140-141`; callback error raises at `:142-143`; `record_event_produced(topic=topic, event=event_type)` is only at `:144`, after the wait succeeds.
  - `src/pingpong/infrastructure/metrics.py:43-47` — `events_produced_total` counter definition (labels `service`, `topic`, `event`).
  - `src/pingpong/bootstrap/app.py:34-59` — `_problem` generates a fresh `trace_id` at `:50`, unrelated to any log event.
  - `src/pingpong/bootstrap/app.py:92-101` — `handle_publish_error` logs only `event_publish_failed` with `path` at `:94`, then returns fixed 503 problem; does not include exception category, phase, or `trace_id`.
  - `src/pingpong/adapters/inbound/http.py:31-35` / `application/use_cases/.../handler.py` — all adapter failure phases propagate the same `EventPublishError` type.
  - `tests/integration/test_runtime_surfaces.py:175` — factory test helper monkeypatches `record_event_produced` to a no-op, removing metric semantics from generated runtime coverage; `:269-284` timeout test does not assert late callback metric.
  - `reviews/R1.md:24`, `reviews/R2.md:24`, `reviews/R3.md:27`.
- **Root cause:**
  - **A. Callback-side acknowledgement accounting:** The produced-event counter is incremented in the request/waiter thread only after `delivery.done.wait()` returns successfully. If the HTTP wait times out and the broker later positively acknowledges the record (`on_delivery(None)` sets the abandoned `_Delivery`), the event was delivered but `events_produced_total` is never incremented. The counter therefore measures “waiter observed success before deadline,” not “broker acknowledged the record,” and undercounts during broker-latency incidents.
  - **B. Failure taxonomy and log correlation:** Enqueue/produce exception, asynchronous delivery error, and local timeout all surface as the same HTTP problem (`code=event_publish_failed`, fixed detail) and the same warning log (`event_publish_failed`, `path` only). The 503 response includes a random `trace_id` generated inside `_problem()` that is never logged, so an operator cannot correlate a client-visible error with a log line or distinguish a known local rejection from an ambiguous timeout/delivery error (nor from future overload/poller-failure categories). Raw Kafka exception text is (correctly) suppressed, but the replacement loses bounded operational categories.
- **Affected artifacts:** `src/pingpong/adapters/outbound/kafka.py` (`_Delivery`, `on_delivery`, `_publish`), `src/pingpong/application/contracts.py` (`EventPublishError` possibly carrying bounded reason), `src/pingpong/bootstrap/app.py` (`_problem`, publish exception handler), `src/pingpong/infrastructure/metrics.py`, dashboards, tests.
- **Shared component digest:** `kafka.py` `sha256:8f32d6cd3527edceafedb747cf8912b0710a499c0586f198bf5dda542027b01e`; `app.py` `sha256:61f30234a7120abcb11550cb2bfd455d465e2a7e7e6c8e37fe05b4a0a11e9192`; `metrics.py` `sha256:b75bd82c87ef7ef455e32d03841cba1aa03d4f1b5e4efeca0ac16e9776a4b8ba`; `contracts.py` `sha256:69b50dc03640471b99771bad881b0157b9c1bcdb3a5f206387b8317b7a6891cc`. Identical in R1/R2/R3.
- **Origin:** Shared protected generator `kafka_source` + `bootstrap/app.py.j2` + `metrics_source`.
- **Owning layer:** Factory generated Kafka outcome reporting + HTTP problem/logging layer + metric definitions/dashboard contract.
- **Preconditions:** Broker acknowledgement latency exceeds `delivery_timeout_seconds` (late positive callback after 503), or any publish failure incident requiring operators to distinguish enqueue rejection vs delivery failure vs ambiguous timeout; any late callback path; logs response trace correlation.
- **Gate escape:** G5 timeout test uses a fake and only checks `EventPublishError`/elapsed; `_make_adapter` monkeypatches `record_event_produced` to no-op, so metric placement is untested. No test invokes late callback after timeout or inspects structured logs/trace IDs. G9/dashboard checks assert expected metric series exist, not whether callback-side acknowledgements are counted or failure categories are bounded. Reviewers identified via source.
- **Proposed remediation:**
  1. Increment `events_produced_total(topic=..., event=...)` in the delivery callback on positive broker acknowledgement (`err is None`), capturing bounded `topic`/`event` in the closure, independent of whether any waiter is still waiting. The increment must happen exactly once per acknowledged record and must remain thread-safe (`prometheus_client` counters are thread-safe; keep labels bounded).
  2. Track request-visible timeout/ambiguous outcomes separately (e.g. bounded failure counter labels or a separate `event_publish_timeout_total` / outcome counter) so operators can see both broker acknowledgements and HTTP deadlines. Do not silently redefine existing dashboard semantics without updating/tests documenting the new meaning of `events_produced_total` (broker-acknowledged count).
  3. Attach a bounded failure reason/category to `EventPublishError` (e.g. `enqueue_error`, `delivery_error`, `timeout`/`ambiguous`, plus future `poller_failed`, `overloaded`), derived from fixed constants — never raw exception text or broker endpoints.
  4. Correlate logs and responses: generate `trace_id` once before logging, pass it into `_problem()` so response body/header and structured log share it; log bounded `reason`, `path`, and `trace_id` once in the publish handler. Keep the public problem shape/code compatible (or deliberately version contract); do not leak broker details. Distinguish known local rejection from ambiguous timeout in logs/metrics (HTTP may remain 503 with same client-facing detail to preserve contract).
  5. Tests: fake producer timeout followed by late successful callback increments `events_produced_total`; callback error does not; enqueue exception does not; late callback after timeout counted once; log capture for each category asserts distinct bounded reason and `trace_id` equals response body trace ID; assert raw broker error/secret absent; timeout/outcome counter increments; update runtime test helper to not globally no-op metric assertions (or explicitly test metric separately).
- **Executable enforcement:** Generated runtime tests for callback-side metric + late ack + log/trace correlation; remove `record_event_produced` monkeypatch from the test path that should exercise metrics; factory mutation moving metric back to waiter or collapsing failure reasons must fail; ratchet lesson `callback-ack-metrics-and-publish-log-correlation`; required nodes; dashboard/query test if new metric names/labels added.
- **Regression requirements:** Successful publish increments once; timeout followed by no ack does not increment ack counter but increments timeout/outcome metric; timeout followed by late ack increments ack counter once; callback error/timeout distinguished in logs; response trace id matches log line; labels remain bounded (no raw exception/endpoint); existing problem shape/schema tests pass; dashboards updated if new series.
- **Applicability beyond PingPong:** All generated Kafka producer services and all generated HTTP services using the shared `_problem`/publish-handler logging path. Any service whose event counter is consumed by dashboards/SLOs needs the corrected acknowledgement semantics. Applies to EchoChain and consumer+producer renders analogously (consumer ack metrics, if any, should follow same principle).

---

### NEW-06 — Served OpenAPI metadata drift, private cache wiring, and self-referential contract test

- **ID:** `NEW-06` (`openapi-metadata-drift-and-self-referential-test`)
- **Severity by reviewers:** R1 Low, R2 Low, R3 Low.
- **Evidence file:line:**
  - `src/pingpong/infrastructure/openapi.py:8-18` — embedded `OPENAPI_CONTRACT` has `"info": {"title": "pingpong API", "version": "0.1.0"}` at lines 9-13 (generated literal); source contract `specs/pingpong/contracts/openapi.yaml:2-4` declares `info.title: PingPong` and `version: 0.1.0`.
  - `src/pingpong/bootstrap/app.py:155` — FastAPI constructor title `"pingpong API"`; `:219-220` — assigns private `app.openapi_schema = OPENAPI_CONTRACT` and `app._openapi_routes_version = app.router._get_routes_version()`.
  - `tests/integration/test_runtime_surfaces.py:522-524` — `assert app.openapi() == OPENAPI_CONTRACT` compares app method to the same module constant imported at line 18 (`from pingpong.bootstrap.app import OPENAPI_CONTRACT, create_app`); does not GET `/openapi.json` or compare with source contract.
  - `packages/factory/src/service_factory/render/sources.py:994-1036` — `openapi_source` constructs `"info": {"title": f"{service_name} API", "version": "0.1.0"}` at line 1021; `NormalizedSpec` (`spec/models.py:81-88`) has no API `info` metadata fields, and deterministic validation only validates required title/version fields (`spec/deterministic.py:724`) without preserving them.
  - `packages/factory/tests/test_m01_remediation.py:562-591` — factory test `test_generated_openapi_contract_matches_the_source_spec` asserts `contract["openapi"]`, paths, operationId, summary, responses, response descriptions/schemas, and request schema, but **never asserts `contract["info"] == raw["info"]`**; `render/sources.py:1570-1572` template test is the self-referential runtime test.
  - `reviews/R1.md:26`, `reviews/R2.md:26`, `reviews/R3.md:26`.
  - Framework check: installed FastAPI 0.168.5 has `_openapi_routes_version`/`router._get_routes_version`; private attributes exist today but are not a public API contract.
- **Root cause:** Two coupled generator/test-oracle defects:
  1. **Metadata loss in generation:** The normalized spec/render context drops the source OpenAPI `info` block (title/version), and `openapi_source` synthesizes `f"{service_name} API"`/`0.1.0`. For PingPong the served title is `pingpong API` while the supplied contract says `PingPong` (version happens to match; EchoChain similarly `echo-chain API` vs `EchoChain`, and other metadata like description/version would be dropped). Wire schemas/paths/responses otherwise match, making this descriptive today but a real contract-fidelity gap.
  2. **Self-referential / incomplete verification:** The runtime test imports `OPENAPI_CONTRACT` from the same module assigned to the app and compares it to `app.openapi()`; it cannot detect drift between the source contract and the generated constant, nor verify the actual `/openapi.json` HTTP response or private FastAPI cache behavior. The factory test compares generated schema to raw source for operations/responses but omits `info`, so both test layers pass while metadata drifts. Serving via private `app.openapi_schema` and `_openapi_routes_version` is upgrade-sensitive.
- **Affected artifacts:** `src/pingpong/infrastructure/openapi.py`, `src/pingpong/bootstrap/app.py`, `tests/integration/test_runtime_surfaces.py`, `specs/pingpong/contracts/openapi.yaml` (source oracle), generator `render.sources:openapi_source`, `spec/models.py`, `spec/deterministic.py`, `render/spec_surfaces.py`, factory `test_m01_remediation.py`.
- **Shared component digest:** `openapi.py` `sha256:2bf30d01c968a31683a570a2104ea35be07bee9b03d6d16d68e44dcb5be68300`; `app.py` `sha256:61f30234a7120abcb11550cb2bfd455d465e2a7e7e6c8e37fe05b4a0a11e9192`; `test_runtime_surfaces.py` `sha256:a1989d3da92ed44b810d0bd721d7cdb775817bd1d644d9301793620a53d71780`. Identical in R1/R2/R3.
- **Origin:** Shared protected generator: spec normalization + `openapi_source` + app template + generated runtime test + factory contract test oracle omission.
- **Owning layer:** Factory spec model/normalizer + deterministic renderer + generated app bootstrap + verifier test generation.
- **Preconditions:** Any generated HTTP service whose source contract has metadata different from `${service_name} API` (all current fixtures: `PingPong`, `EchoChain`); future source metadata/schema changes; FastAPI upgrade changing private cache fields.
- **Gate escape:** `test_served_openapi_matches_generated_contract` passes by construction; factory `test_generated_openapi_contract_matches_the_source_spec` omits `info`; G5 only requires the node to pass, G8 smoke doesn't inspect `/openapi.json`, G9 observability doesn't compare contract metadata; reviewers caught via fixture comparison/source.
- **Proposed remediation:**
  1. Preserve source OpenAPI `info` (at minimum title and version; consider description/other supported metadata as needed) through deterministic normalization into `NormalizedSpec`/render context, and use it verbatim in `openapi_source` (and align FastAPI constructor metadata). Update spec digest/validation/fixtures deliberately if normalized spec schema changes; add a factory test that `OPENAPI_CONTRACT["info"] == raw_contract["info"]` and covering metadata escaping/special characters.
  2. Serve the canonical document through a **public/supported override** rather than assigning private `_openapi_routes_version`/`openapi_schema`: e.g., a thin `FastAPI` subclass overriding public `openapi()` to return a deep copy/constant, or register an explicit `/openapi.json` route returning `JSONResponse(OPENAPI_CONTRACT)` and configure docs URLs/`openapi_url` accordingly; verify `/docs` works. Remove private cache mutation.
  3. Make the test oracle **independent and HTTP-level**: generated runtime test should call `GET /openapi.json` on the app/ASGI transport and compare the actual JSON response to an independent canonical fixture rendered directly from the raw source contract (or injected at render time from the raw contract, not the same `infrastructure/openapi.py` constant). Factory tests should compare rendered contract vs raw source including `info`. At minimum the runtime test must not import the constant from the app module as its only oracle.
  4. Tests: source title/version match; actual `/openapi.json` response matches canonical fixture; `/docs` still serves; mutation that drops metadata, changes app.openapi wiring, or returns stale constant fails; both fixtures; special-character escaping.
- **Executable enforcement:** Update factory `test_m01_remediation.py` to assert `info` equality and add a runtime/ASGI test for `/openapi.json`; add/update mutation cases (weakened served OpenAPI, metadata drift) requiring failures; ratchet lesson `served-openapi-contract` updated with independent oracle and metadata check; keep node in `_FACTORY_CONTRACT_TEST_NODES`; both fixtures.
- **Regression requirements:** Served `/openapi.json` matches source contract including `info`/paths/operations/responses/media types/schemas; `/docs` remains functional; no private FastAPI cache assignment; tests fail if generated constant is altered independently or app serving is disconnected; JSON escaping still correct for special chars.
- **Applicability beyond PingPong:** All generated HTTP services (`PingPong`, `EchoChain`, synthetic services); metadata fidelity is service-agnostic. Any generated service with OpenAPI docs is affected by the generator metadata loss; private FastAPI wiring affects every generated app.

---

### NEW-07 — Compose Kafka healthcheck host listener (verification result: not reproduced; claim contradicted)

- **ID:** `NEW-07` (`compose-kafka-healthcheck-host-listener`)
- **Severity by reviewers:** R3 **Medium** only (one manifestation; R1/R2 did not report it). Keep the reviewer severity for traceability, but mark **verification status: unconfirmed / contradicted for the claimed scenario**.
- **Evidence file:line:**
  - `compose.yaml:12-14` — API `depends_on: kafka: condition: service_healthy`.
  - `compose.yaml:28-47` — Kafka broker includes `KAFKA_LISTENERS: HOST://:9092,CONTROLLER://:9093,DOCKER://:19092`, `KAFKA_ADVERTISED_LISTENERS: HOST://127.0.0.1:${KAFKA_HOST_PORT:-9092},DOCKER://kafka:19092` (`:33-34`), host port mapping `127.0.0.1:${KAFKA_HOST_PORT:-9092}:9092` (`:47`).
  - `compose.yaml:50-59` — Kafka healthcheck at `:54`: `/opt/kafka/bin/kafka-broker-api-versions.sh --bootstrap-server localhost:9092 >/dev/null 2>&1`.
  - `reviews/R3.md:24`, `reviews/R3.md:43-44` (source review limitation: Compose/Docker/Kafka deployment gates were not run).
- **Claimed root cause (R3):** The health command bootstraps through `localhost:9092` inside the broker container, i.e. the HOST listener advertising `127.0.0.1:${KAFKA_HOST_PORT}`. A host port mapping does not open the published port on container loopback; with a non-default `KAFKA_HOST_PORT`, the command can reach the bootstrap socket but not the advertised broker endpoint it follows, so Kafka never becomes healthy and API startup (which depends on `service_healthy`) blocks. Suggested fix: probe `kafka:19092` and verify non-default host port.
- **Verification performed (retained evidence):**
  - `packages/factory/src/service_factory/release/local.py:264-266, 375-381` assigns a **random free port** to `KAFKA_HOST_PORT` for every local Compose deployment (`self.kafka_port = _free_port()`; `_compose_env()` sets `KAFKA_HOST_PORT`), so retained G7 runs necessarily used a non-default `KAFKA_HOST_PORT`.
  - `runs/20261228T184403Z-pingpong-9ceec0/evidence/attempt-0/`: `G7.json` status `pass`, `deploy_ok: true`, `healthy: true`, containers `kafka: healthy` and `api: healthy`; `G7-compose_ps.log` shows Kafka `PublishedPort: 44841`, `Health: healthy`; `G7-deploy.log` shows `kafka-1 Healthy` then `api-1 Started`.
  - `runs/20261228T184403Z-pingpong-210c82/evidence/attempt-0/G7-compose_ps.log`: Kafka healthy with `PublishedPort: 48433` (non-default), API healthy.
  - `runs/20261228T184403Z-pingpong-60924b/evidence/attempt-0/`: `G7.json` status `pass`, healthy; `G7-compose_ps.log` shows Kafka healthy with `PublishedPort: 37145`, API healthy.
  - All three runs completed G7 with Kafka healthy, API started, and G8 smoke passed under KAFKA_HOST_PORT = 44841 / 48433 / 37145. Therefore the claimed failure mode (“with a non-default KAFKA_HOST_PORT … API startup depends on broker health” blocked) did **not** occur in the actual shipped health command.
- **Root-cause assessment:** The narrow factual observation is true: the healthcheck command targets `localhost:9092` (the HOST listener) rather than the internal `DOCKER` listener `kafka:19092`, and host port publishing does not create a listener on container loopback at the random port. However, the conclusion that the command fails because it follows the advertised endpoint is **not reproduced**; the shipped `kafka-broker-api-versions.sh` command succeeds via the bootstrap socket in all retained runs regardless of the advertised random host port. The root cause claim is therefore **not established** (likely a source-review false positive; R3 explicitly did not run Compose/Docker). No production code defect is proven by this evidence.
- **Affected artifacts:** `compose.yaml` protected template (`packages/factory/.../templates/golden_path/compose.yaml.j2:76-85`).
- **Shared component digest:** `compose.yaml` `sha256:1fcac354837ccf32427ad92771ee1b1975034c9e379a551b53339ae2c3186f80` (same in all three).
- **Origin:** Shared protected Compose template; issue hypothesis only.
- **Owning layer:** Factory Compose template (potential future hardening, not a confirmed bug).
- **Preconditions claimed:** Non-default `KAFKA_HOST_PORT`; not reproduced under that exact precondition in retained evidence.
- **Gate escape:** Not a gate escape because the defect was not observed; conversely, G7 actually exercised non-default `KAFKA_HOST_PORT` and passed, which was missed by the source-only reviewer.
- **Proposed remediation / decision:**
  - **Do not implement a bug fix asserting the unverified root cause.** Record `NEW-07` as an unconfirmed source-review hypothesis with contradicting retained G7 evidence.
  - Optional clarity/defense-in-depth hardening (only after live verification): probe the internal advertised listener (`kafka:19092` or `localhost:19092`) instead of the HOST listener `localhost:9092`, so the healthcheck uses the same internal path as the API; verify inside the broker container that DNS/name resolution (`kafka`) works and that the healthcheck still passes under default and random host ports. This is semantic cleanup, not a confirmed availability fix. R3's requested regression “verify startup with a non-default published host port” is already effectively exercised by G7; preserve that coverage explicitly (e.g., factory test asserting G7 uses a non-default `KAFKA_HOST_PORT`).
  - If adopting internal-listener probe, update `compose.yaml.j2` and add a structural factory test + rerun G7 (and an intentional negative test with broker unreachable) before claiming fix.
- **Executable enforcement:** No new ratchet defect lesson until reproduction. If the hardening is adopted, add factory structural assertion that the Kafka healthcheck targets the internal listener and a G7/live test under non-default `KAFKA_HOST_PORT`; otherwise add a comment in review/limitations documenting why R3's claim was not substantiated.
- **Regression requirements:** If changed, Compose Kafka must become healthy under both default and non-default host ports; API `depends_on` must still proceed only after practical broker readiness; healthcheck must not hang beyond its timeout. Current evidence shows existing behavior already satisfies startup under random ports.
- **Applicability beyond PingPong:** All generated Compose stacks share this healthcheck template (PingPong, EchoChain, synthetic services). Because it is unsubstantiated, do not propagate a fix as if proven; if hardening is desired, apply template-wide and test one rendered stack with non-default host port.

---

### NEW-08 — Native librdkafka client logging leaks broker endpoints, contradicting generated docs

- **ID:** `NEW-08` (`native-kafka-client-endpoint-logging`)
- **Severity by reviewers:** R3 Low.
- **Evidence file:line:**
  - `docs/architecture.md:48` — states “Logs are JSON lines on stdout written with structlog. Settings, broker endpoints, SASL credentials and other secrets are never logged; configuration is loaded only from the environment or a local `.env` file.”
  - `src/pingpong/adapters/outbound/kafka.py:79-101` — `Producer(config)` and `AdminClient(self._admin_config)` are constructed with default confluent-kafka/librdkafka logging; no `log_cb`, `debug` suppression, or redaction routing.
  - `src/pingpong/infrastructure/logging.py:9-29` — `configure_logging` configures Python/structlog only; no librdkafka log callback bridging; native librdkafka logs emit directly to stderr with default `%3|...` format, outside JSON/structlog/redactor.
  - `reviews/R3.md:28`, `reviews/R3.md:58`.
- **Dynamic verification performed (read-only probe):** Using the factory environment's `confluent-kafka` 2.16.2, constructed a `Producer({"bootstrap.servers": "127.0.0.1:65534", "message.timeout.ms": 500})`, produced one record, and flushed for 1.0 s. Native librdkafka wrote lines to stderr such as:
  `%3|...|FAIL|rdkafka#producer-1| [thrd:127.0.0.1:65534/bootstrap]: 127.0.0.1:65534/bootstrap: Connect to ipv4#127.0.0.1:65534 failed: Connection refused ...`
  These lines are not JSON/structlog and include the broker endpoint verbatim. No SASL credential was observed in this probe, matching R3's “no credential leak established”.
- **Root cause:** Native librdkafka diagnostics bypass the generated structured-logging/redaction pipeline and by default print broker endpoints (and potentially connection details) to stderr at error/warning levels. The generated architecture documentation makes an unconditional claim that broker endpoints/secrets are never logged, which is false for native client diagnostics. No test captures native stderr or asserts redaction.
- **Affected artifacts:** `src/pingpong/adapters/outbound/kafka.py` (Producer/AdminClient config), `src/pingpong/infrastructure/logging.py`, `docs/architecture.md` / `README.md`, tests.
- **Shared component digest:** `kafka.py` `sha256:8f32d6cd3527edceafedb747cf8912b0710a499c0586f198bf5dda542027b01e`; `logging.py` `sha256:9679313b404da820e28db94a188ccbf66dc66a90b7d22514d8b6502fe43d437a`; `architecture.md` `sha256:4c04397f6915e136f912a6d9dfca15596e23424a51b6fb880166338c84a35856`. Identical in R1/R2/R3.
- **Origin:** Shared protected generator Kafka config + logging template + architecture docs template.
- **Owning layer:** Factory generated Kafka adapter logging configuration and generated observability documentation.
- **Preconditions:** Broker connection failure/retry or any librdkafka error/warning event that logs connection metadata (e.g., broker outage, DNS failure, SASL/TLS handshake error); endpoints may be private hostnames/IPs; default librdkafka log level emits errors/warnings.
- **Gate escape:** G3/G4 static/unit; G5 fakes mock producer and don't exercise native logging; G7/G8 use captured Compose logs but only check smoke/health, not redaction/content; docs are not tested against offending native log output; reviewers (R3) spotted documentation mismatch by source.
- **Proposed remediation:** Two acceptable policy choices, with verified caveat:
  1. **Preferred:** configure librdkafka logging through a controlled callback/redaction bridge (e.g., librdkafka `log_cb` or Python logging handler receiving native logs), sanitize/strip broker endpoints and credentials, emit bounded structured records through structlog at bounded levels; disable or narrow native stderr duplication if possible; verify the exact confluent-kafka 2.16.2 config key/behavior so no native path remains unredacted. Add tests that induce a connection failure and assert configured endpoint strings/credentials do not appear in captured logs/stderr and that structured output remains valid.
  2. **Documentation-only boundary (if redaction is deferred):** Narrow `docs/architecture.md`/README to distinguish application/structlog logs from native librdkafka client diagnostics, explicitly noting endpoints may appear in native stderr and that SASL credentials are not logged by application code; still prefer redaction for privacy. A docs assertion can enforce the boundary text, but runtime leak remains.
  - Ensure exception/log paths don't add endpoints; keep no raw exception in HTTP responses (already true).
- **Executable enforcement:** If redaction implemented: generated runtime test with fake/real Producer config asserting `log_cb`/redaction handler is installed and injected endpoint/secret is redacted; mutation removing callback/redaction fails; factory structural test on generated adapter config; ratchet lesson e.g. `native-kafka-log-redaction`. If documentation-only: factory test asserting architecture docs state the native-log boundary; ratchet documentation assertion; note residual runtime endpoint visibility in limitations.
- **Regression requirements:** Structured application logs remain valid JSON; connection-failure test demonstrates no configured endpoint/secrets in captured logs (or documented boundary matches observed behavior); no HTTP response leaks changed; producer/consumer behavior unaffected; tests both fixtures.
- **Applicability beyond PingPong:** Every generated Kafka-producing service uses `confluent_kafka.Producer`; generated consumer services use `confluent_kafka.Consumer` (same native logging issue). The architecture/README claim is generated service-agnostically and should be fixed template-wide.

---

### M01-F05 residual — Real-broker test stops at first match; exactly-one assertion is fake-only

- **ID:** `M01-F05` residual (`delivery-and-contract-tests-too-weak`)
- **Severity by reviewers:** Original M01 Medium; all three re-evaluation reviews still report the residual as Medium (R1/R2/R3 finding tables line 25; `before-after.md:25`).
- **Evidence file:line:**
  - `tests/integration/test_contract.py:593-650` — `_consume_matching` polls from `min_offsets`, filters by key/event/marker, and returns the **first** matching record at `:643-647`, closing the consumer in `:648-649`.
  - `test_contract.py:653-700` — `_consume_event_groups` loops correlation groups and validates each returned single record; no count of duplicates beyond the first match.
  - `test_contract.py:542-583` — `_capture_end_offsets` already captures high-watermarks before POST (`min_offsets` used only as lower bound at `:621-630`), not as an exact-one/count assertion.
  - `test_contract.py:758-769` — `test_http_kafka_event_contract_schema` captures offsets, POSTs smoke, calls `_consume_event_groups`, and returns after one matched record per group.
  - `tests/integration/test_runtime_surfaces.py:287-301` — `test_kafka_publish_creates_exactly_one_record` counts `fake.records` in the in-memory `_FakeProducer` list, i.e., adapter `produce()` invocations; `:479-498` `test_http_response_waits_for_publish_and_publishes_once` counts fake publisher calls (`publisher.calls`), not broker records.
  - Factory source: `packages/factory/src/service_factory/render/sources.py:2317-2382` (`_consume_matching` returns first match), `:2383-...` (`_consume_event_groups`), `:2489...` (`test_http_kafka_event_contract_schema`); factory mutation `test_m01_remediation.py:143-166` (`duplicate-record-publish`) only tests the fake-adapter runtime node.
  - `reviews/R1.md:25`, `reviews/R2.md:25`, `reviews/R3.md:25`; `before-after.md:25`; `LIMITATIONS.md:44`.
- **Root cause:** The generated real-broker integration oracle verifies **existence** of a matching record, not **cardinality** for the accepted request. It returns at the first matching record and closes the consumer, so a duplicate record with the same `ping_id`/marker arriving later (or already present after the first) is never observed. The generated runtime-surface “exactly one” test only counts calls to a fake producer in memory; it cannot detect broker-side duplicates caused by retries, non-idempotent producer configuration, or a regression that emits a duplicate without a second `produce()` call in the fake. The existing factory mutation (two `produce()` calls) is caught by the fake test, which masks the fact that the real-broker test would still pass on the duplicate record; there is no oracle assertion or mutation test for “first match only” duplicate-detection in the real contract oracle. This is distinct from `NEW-06` (self-referential OpenAPI oracle): different test surface and root cause.
- **Affected artifacts:** `tests/integration/test_contract.py` (`_consume_matching`, `_consume_event_groups`, `test_http_kafka_event_contract_schema`), `tests/integration/test_runtime_surfaces.py` (exactly-one fake test), factory `render.sources:integration_tests_source`, `gates/runner.py:_FACTORY_CONTRACT_TEST_NODES`, factory tests/mutations.
- **Shared component digest:** `test_contract.py` `sha256:71c9ae41499914c8bb8f45cd5a80f46de78257c0cd9a1e1e7e1890fab939b118`; `test_runtime_surfaces.py` `sha256:a1989d3da92ed44b810d0bd721d7cdb775817bd1d644d9301793620a53d71780`. Identical in R1/R2/R3.
- **Origin:** Shared protected generator test-oracle generation (`integration_tests_source`, `runtime_tests_source`) and verifier gate required-node criteria.
- **Owning layer:** Factory verifier/contract-test generation (`integration_tests_source`) + G5 oracle enforcement; generated test surface.
- **Preconditions:** A duplicate broker record for one accepted HTTP request (`ping_id`), e.g., adapter/network retry without idempotence, a regression calling produce twice indirectly, or broker/client duplicate delivery; the existing fake test may still pass if the duplicate arises outside adapter call count; shared broker noise not filtered by unique key/marker; observation window ends at first match.
- **Gate escape:** G5 real-broker test passes on first match; fake exactly-one test only observes adapter calls; factory `duplicate-record-publish` mutation tests fake test, not broker oracle duplicate detection; no bounded observation window or “fail on second match” assertion; all three runs G5/G7/G8 passed despite the gap. Reviewers explicitly flagged the residual from static review.
- **Proposed remediation:**
  1. Extend the generated contract test (factory `integration_tests_source`) with a **bounded exactly-one broker check**:
     - Capture controlled starting offsets/high-watermarks before POST (existing `_capture_end_offsets` mechanism; isolated testcontainer or unique `ping_id`/marker for shared brokers).
     - Consume **all** correlated records for the captured `ping_id`/marker from those starting offsets until a bounded observation deadline/quiet window (and/or all partition high-watermarks captured after response plus grace window); assert count == 1. Fail with key/topic/partition/offset diagnostics if count > 1 or 0.
     - Keep the HTTP response/ack ordering assertions and 503/422 checks intact; ensure consumer closure in `finally`.
  2. Keep the fast fake-producer exactly-one test as lower-level feedback, but do not treat it as the broker exactly-one oracle; fix or isolate its metric monkeypatching only where needed.
  3. Add deterministic oracle-sensitivity tests: a factory unit test feeding duplicate matching records through the generated helper/consumer abstraction must fail; a mutation restoring “return on first match”/dropping duplicate check must fail G5; retain/update `duplicate-record-publish` mutation with the factory-owned duplicate fixture. Ideally add a real-broker duplicate simulation path (e.g., injected driver that writes a second record for the same key in an isolated topic) if feasible without flakiness; otherwise documented bounded observation limitation.
  4. Document the bounded observation window/flakiness tradeoff and ensure timeout budgets fit DoD `timeout_s=30` and test time limits.
- **Executable enforcement:** Update generated `test_contract.py` via `integration_tests_source`; keep `test_http_kafka_event_contract_schema` in `_FACTORY_CONTRACT_TEST_NODES`; add factory oracle tests + mutation (`first-match-return`/duplicate-record) with G5 required-node sensitivity; ratchet lesson e.g. `broker-exactly-one-oracle`; run both PingPong and EchoChain renders (isolated testcontainer or unique marker).
- **Regression requirements:** Exactly one matching record passes within timeout; duplicate second record (same key/ping_id/marker) causes failure; zero records still fails; pre-existing unrelated records before `min_offsets` are ignored; shared broker noise doesn't cause false duplicates; consumer cleanup guaranteed; fake tests remain; no change to contract success path.
- **Applicability beyond PingPong:** All generated Kafka-producing services (`PingPong`, `EchoChain`, synthetic producer renders); should apply to any event contract whose DoD implies one event per accepted HTTP request; also relevant to consumer result events if exactly-one emission is contractual.

---

### NEW-09 — Model-specific domain timestamp semantics (two distinct root causes)

`NEW-09` was grouped in the failure registry as `model-specific-domain-timestamp-semantics` with two manifestations. Because they affect different model-written files and have different root causes/remediations, they are separated here as **09a (R1)** and **09b (R2)**, both under `NEW-09` for traceability. **Neither is shared protected code**; R3 has neither finding.

#### NEW-09a — R1: `ponged_at` documented as acknowledgement instant but sampled before publish

- **ID:** `NEW-09a` (part of `NEW-09`; R1 manifestation)
- **Severity by reviewers:** R1 Low (R2 did not report this; aggregate `NEW-09` severity Low).
- **Evidence file:line (R1 workspace only):**
  - `src/pingpong/domain/ping.py:89-95` — `Ping` docstring: “A received ping together with the instant it is acknowledged.”
  - `ping.py:105-120` — `Ping.accept`: docstring “stamp the ping with an id and ack instant”; sets `ponged_at` from `utc_now()`/injected clock before publish.
  - `ping.py:137-140` — property docstring `ponged_at_text`: “The acknowledgement instant rendered for the event payload.”
  - `src/pingpong/application/use_cases/accept_ping/handler.py:55-63` — handler calls `Ping.accept(..., ponged_at=self._clock())`, then `publish_pong(...)`; timestamp is sampled **before** the Kafka publish/ack.
  - `src/pingpong/adapters/outbound/kafka.py:123-145` — payload is built and enqueued with that already-created `ponged_at`; actual broker acknowledgement occurs later in callback; contract `specs/pingpong/contracts/events.yaml:36-37` only requires `format: date-time` (no semantic requirement that it equal broker ack time).
  - `tests/unit/test_ping_domain.py` test name `test_accept_stamps_id_and_ack_instant` (R1 test).
  - `reviews/R1.md:27`.
- **Root cause:** Model-written domain documentation/test naming conflates the event payload creation/reference timestamp with the broker acknowledgement instant, while the implementation stamps `ponged_at` before publishing. Consumers or maintainers may interpret `ponged_at` as delivery/ack time and compute incorrect latency. This is a semantic/documentation correctness issue, not a live wire-format failure: the emitted value is a valid RFC 3339 UTC timestamp in `YYYY-MM-DDTHH:MM:SSZ` format and matches the contract's `date-time` schema.
- **Affected artifacts:** R1 model-writable `src/pingpong/domain/ping.py`, `src/pingpong/application/use_cases/accept_ping/handler.py`, R1 unit test names; emitted event payload interpretation/docs. Not protected shared code.
- **Shared component digest:** Not shared; R1 model-specific files: `ping.py` `sha256:688b8b16b57b70bd7a5612fd4eea747bef610edaebbfc4ada66f72f77387caef`; R1 `handler.py` `sha256:6486ebe6103a98be98efc84219c8c0f8091be8efe7b515617500f38797a96ad4`. (R2/R3 have different writable files; R1 domain differs from R3 `ping.py` `sha256:6e7946cdd988d9d26082efe7d7255d70fbd47e074c02467760e1701ef79054fd`.)
- **Origin:** Model-generated writable domain/use-case code (R1); not factory protected defect.
- **Owning layer:** Generated service domain/use-case implementation (writable model code) plus missing semantic wording in contract/spec guidance.
- **Preconditions:** Maintainer/consumer reads domain docs or event field semantics and assumes `ponged_at` is broker acknowledgement time; latency analysis or downstream ordering logic relying on that interpretation; no live normal-path contract violation.
- **Gate escape:** G1–G9/contract tests validate schema/type/format (`date-time`) and correlation, not the semantic meaning of field names/docstrings; unit test names reinforce the ambiguity; independent review caught it. R1 also notes event contract only requires date-time.
- **Proposed remediation:**
  1. Correct R1 domain docstrings/names/tests to describe `ponged_at` as the timestamp when the pong payload/reference was created (or “event payload timestamp”), explicitly noting it is sampled before broker acknowledgement and is not an ack/delivery timestamp. Rename unit test describing ack instant accordingly.
  2. If product/contract needs delivery/ack timing, record it separately in adapter metrics/logs (e.g., delivery latency measured from publish call to callback), not by repurposing `ponged_at` unless the event contract is explicitly changed (would require schema/semantic version update).
  3. For model-generation prevention, consider adding semantic guidance to the spec/contract descriptions or generator prompt/architecture docs (factory-level, service-agnostic) that timestamps in event payloads are payload-creation times unless contract says otherwise; avoid adding a brittle comment-only assertion; optionally have contract docs describe field semantics.
- **Executable enforcement:** Low value for comment wording; behavioral test can assert emitted `ponged_at` is generated before publish/kafka callback and is a valid RFC3339 UTC timestamp (existing unit test can be clarified). If adding semantic field descriptions to generated architecture/docs, add a structural factory test asserting guidance; review/checklist item. No new ratchet lesson required solely for doc wording unless a factory doc convention is introduced.
- **Regression requirements:** Emitted `ponged_at` remains valid RFC3339 `date-time` normalized to UTC `Z`; timestamp is not moved after publish unless contract/product decision; unit tests/docs no longer claim broker ack instant; any new delivery-latency metric has explicit separate naming/semantics; live HTTP/Kafka contract tests green.
- **Applicability beyond PingPong:** Model-specific to R1's PingPong domain; general guidance applies to any generated service with timestamp fields (event payloads commonly use occurrence/creation time). Factory can improve prompt/architecture docs service-agnostically; do not falsely attribute to protected generator code.

#### NEW-09b — R2: `normalize_timestamp` claims RFC 3339 but accepts broader ISO grammar

- **ID:** `NEW-09b` (part of `NEW-09`; R2 manifestation)
- **Severity by reviewers:** R2 Low (R1 did not report this; aggregate `NEW-09` severity Low).
- **Evidence file:line (R2 workspace only):**
  - `src/pingpong/domain/entities.py:81-96` — `normalize_timestamp` docstring: “Normalize a datetime or RFC 3339 string to UTC `Z` format”; implementation replaces trailing `Z`/`z` with `+00:00` at `:88-89`, then `datetime.fromisoformat(candidate)` at `:91-93`; rejects naive at `:94-95`; formats UTC at `:96`.
  - `tests/unit/test_ping_domain.py:89-92` — rejection test covers only `"not-a-timestamp"` and timezone-free `"2025-01-02T03:04:05"`; no separator/basic-format/RFC3339-strict grammar tests.
  - `src/pingpong/application/use_cases/accept_ping/handler.py:35-47` — live handler calls `Pong.from_ping(..., ponged_at=self._clock())` with a `datetime` (not raw external string); `domain/entities.py:123-145` formats internal datetime; live path emits valid normalized UTC string. The over-broad acceptance affects internal callers/unit API, not ordinary wire output.
  - `reviews/R2.md:27`.
- **Dynamic verification performed (read-only):** Executed `normalize_timestamp` from R2 workspace using factory Python 3.14.10:
  - accepted `"2025-01-02 03:04:05+00:00"` (space separator) → `2025-01-02T03:04:05Z`;
  - accepted `"20250102T030405+0000"` (basic format) → normalized;
  - accepted `"2025-01-02X03:04:05+00:00"` (arbitrary separator accepted by `fromisoformat`) → normalized;
  - accepted standard `"2025-01-02T03:04:05Z"`.
  Python's `datetime.fromisoformat` accepts broader ISO 8601 forms than RFC 3339 (space/X separators, compact forms), confirming R2's claim.
- **Root cause:** `normalize_timestamp` documents and conceptually claims strict RFC 3339 string input, but delegates parsing to `datetime.fromisoformat`, whose Python 3.14 grammar accepts non-RFC3339 ISO 8601 forms (space/X separator, basic dates/times, etc.). Unit tests check only two invalid shapes, so out-of-contract strings can be accepted internally without notice. Output is normalized to valid RFC3339 UTC, and generated live path does not feed untrusted strings into this parser; impact is an internal API/semantic-validation gap.
- **Affected artifacts:** R2 model-writable `src/pingpong/domain/entities.py` (`normalize_timestamp` docstring/parser), `tests/unit/test_ping_domain.py`; not protected shared code.
- **Shared component digest:** Not shared; R2 model-specific files: `entities.py` `sha256:2b0b964c85d94abc7df44c431a4c4699947b21efbb71b4fe3d58071cace10953`; R2 `handler.py` `sha256:d859da8a63f0d7a6ee42b282e904c4b5faaa6a3101fd8f3b0fffe803ac50948d`; R2 `test_ping_domain.py` `sha256:a86eef5a1a328d1416251795cf08837e2816211af6c56002211e24bc3b106daf`. (R1/R3 use different domain files and hashes.)
- **Origin:** Model-generated writable domain code (R2); not factory protected defect.
- **Owning layer:** Generated service domain validation implementation/tests (writable model code) plus contract guidance on timestamp parsing.
- **Preconditions:** An internal caller or future code path passes a timestamp string accepted by `fromisoformat` but not RFC 3339 (space/X separator, basic compact format, etc.); external live path currently constructs datetime internally so not triggered on ordinary HTTP requests; unit tests don't check these boundaries.
- **Gate escape:** G3/G4 unit tests pass because test only rejects nonsensical/naive strings; G5/G7/G8/G9 test emitted events (valid normalized output), not parser rejection of broad ISO strings; reviewer R2 caught by inspecting method/docstring and Python behavior.
- **Proposed remediation:**
  1. Enforce strict RFC 3339 for string input before `fromisoformat` (e.g., explicit RFC3339 regex matching `YYYY-MM-DD[Tt]HH:MM:SS[.frac](Z|±HH:MM)` with range validation, then parse) **or** explicitly widen the documented contract to “ISO 8601 accepted by `datetime.fromisoformat`” and add tests for accepted broader forms. Given event/domain docs say RFC 3339, strict validation is more consistent with contract; validate date/time/offset ranges and timezone requirement.
  2. Expand unit tests: reject space separator, `X` separator, basic compact forms, missing offset/naive, invalid month/day/time/offset; accept valid `Z`, offsets, fractional seconds and normalize all to UTC `Z`; preserve datetime input behavior.
  3. Keep live path emitting UTC `Z` from internal datetime; no change needed to event contract.
- **Executable enforcement:** Model-writable unit tests (expanded boundary/negative cases) in generated workspace; optionally factory-level prompt/contract guidance for timestamp normalization patterns; no shared ratchet lesson unless generator adds a reusable timestamp validation helper/template (currently model-specific). If standardized, add generated runtime/unit test for strict RFC3339 parser.
- **Regression requirements:** Strict parser accepts only RFC3339 forms required by contract, rejects out-of-contract forms (`fromisoformat`-only forms), normalizes valid offsets/fractions to UTC `Z`, rejects naive timestamp; `Pong.from_ping` and live event payload unchanged; all existing unit tests updated; no new dependency required.
- **Applicability beyond PingPong:** Model-specific to R2's PingPong domain; general lesson for any generated service that accepts timestamp strings internally or externally (contracts should state strict vs broad parsing and tests should cover parser grammar boundaries). Factory can add semantic guidance but should not misclassify as shared protected defect.

---

## 4. Requested deep-dive analyses

This section answers each requested topic explicitly and cross-references the detailed findings above. All root causes below were verified by source inspection and/or isolated probes; proposed fixes were not applied.

| Requested analysis | Verdict / root cause | Key evidence | Remediation decision & caveats |
| --- | --- | --- | --- |
| **Poller failure supervision** | **Confirmed defect (`NEW-02`)**: `_poll_loop` catches any `poll()` exception and returns with no state/log/waiter notification/readiness check/restart. | `kafka.py:104-115`, `:128-144`, `:146-171`; `app.py:163-174` | Track failure, fail pending/new publishes fast, fail readiness, bounded sanitized log, supervised recovery or controlled restart; test injected `poll()` exception. Do not rely on process restart without read signal. |
| **Bounded publish concurrency** | **Confirmed missing (`NEW-01`)**: no admission cap on concurrent publishes; sync endpoints rely on shared default thread limiter (40) which also serves probes. | `http.py:31-35`, `kafka.py:77,140-143`, `app.py:159-178`; anyio limiter check = 40 | Add dedicated bounded publish capacity/admission deadline; reject overload fast with documented 503; do not just raise threadpool size or freeze workers. Test saturation rejects quickly and preserves probe capacity. |
| **Worker-pool exhaustion** | **Confirmed mechanism (`NEW-01`)**: sync `/ping` holds worker up to 10 s while sync liveness/readiness/metrics share default pool; K8s probe timeout 3 s (Compose readiness client 2 s). | `app.py:159-178`, `kafka.py:77,140`, `deployment.yaml:40-55`, `compose.yaml:15-25` | Make liveness async nonblocking; isolate readiness blocking metadata in separate bounded executor; isolate/offload publish wait from shared default pool; next-second probes should stay responsive under stalled publishes. Severity dispute (R2 High vs R1/R3 Medium) must be resolved separately; code is identical. |
| **Async health probes** | **Confirmed needed (`NEW-01`)**: all three health/metrics routes are sync `def` on shared pool. Making them `async def` is necessary for liveness/metrics but **not sufficient if the body still calls blocking Kafka metadata on the event loop** (`readiness`). | `app.py:159-178`; `kafka.py:146-171` | `liveness` async pure loop; `metrics` nonblocking on loop; readiness `async` route delegating blocking metadata to a dedicated bounded executor with overall deadline; test probe latency under publish saturation. Also address `NEW-02` readiness state. |
| **Pre-parse request byte limit** | **Confirmed missing (`NEW-03`)**: `max_length=256` applies after body read/JSON decode; no Content-Length or streamed receive byte counter; no ingress limit in supplied K8s Service/Compose direct path; validation error list uncapped. | `http.py:14-17,31-35`, `app.py:73-90,191-198`, `entrypoints/api.py:13-18`, `service.yaml:13-17` | Add outermost raw ASGI middleware checking `Content-Length` early and counting streamed `http.request` bytes; reject with documented problem response (413) before parse; derive budget to fit fully escaped valid message per service (PingPong 256 vs EchoChain 512); cap validation errors. Do **not** implement by calling `await request.body()` (buffers the oversized body first). |
| **Readiness deadline** | **Confirmed exceeded (`NEW-04`)**: `ping(timeout=2.0)` can do two sequential 2 s metadata calls (~4 s) vs Compose 2 s client/3 s timeout and K8s 3 s. | `kafka.py:146-160`, `compose.yaml:15-25`, `deployment.yaml:40-47` | One overall monotonic deadline below tightest probe client budget with remaining-time propagation; no follow-up call after deadline; test slow metadata total latency and failure path. |
| **Topic metadata lookup side effects** | **Confirmed (`NEW-04`)**: missing-topic branch calls `list_topics(topic=...)`; Compose sets auto-create true; generated README/architecture explicitly acknowledge readiness may provision missing topic; K8s has no explicit provisioning manifest. | `kafka.py:152-160`, `compose.yaml:44`, `README.md:65-70`, `architecture.md:38` | Make readiness read-only/fail missing topic without topic-scoped creation; provision topic explicitly in Compose/Kubernetes, set Compose auto-create false to prove it, document prerequisite; add fake test asserting no side-effect call. |
| **Callback-side acknowledgement metrics** | **Confirmed undercount (`NEW-05`)**: `record_event_produced` increments in waiter after successful wait; late positive callback after timeout only sets `_Delivery.error` and never increments. | `kafka.py:128-144`, `metrics.py:43-47` | Move positive increment into `on_delivery` (`err is None`), count each ack once independent of HTTP wait; count timeout/ambiguous outcomes separately; generated test helper currently masks metric with monkeypatch; add late-ack test/dashboard update. |
| **Log correlation** | **Confirmed missing (`NEW-05`)**: all publish failure phases produce same problem code/detail and warning `event_publish_failed` with path only; response `trace_id` generated in `_problem` after log and never logged. | `app.py:34-50,92-101`, `kafka.py:132-143`, `contracts.py:9-10` | Generate trace ID once, log bounded failure category + path + trace ID, pass trace ID to `_problem` body/header; keep public problem shape; bounded constants not raw exception/endpoint; test correlation across enqueue/delivery/timeout (and future poller/overload). |
| **Real-broker exactly-one verification** | **Confirmed residual (`M01-F05`)**: real broker oracle `_consume_matching` returns first match; fake exactly-one counts fake produce calls; mutation tests fake only; no duplicate count/observation window. | `test_contract.py:593-650,653-700,758-769`; `test_runtime_surfaces.py:287-301,479-498`; `sources.py:2317-2382` | Consume all correlated records from controlled offsets over bounded window, assert exactly one; keep fake test for fast feedback; add oracle sensitivity test/mutation for duplicate/second-match; verify both fixtures; document window/flakiness tradeoff. |
| **OpenAPI metadata drift** | **Confirmed (`NEW-06`)**: generator hardcodes title `${service_name} API` and discards source `info` (`PingPong` vs `pingpong API`); `NormalizedSpec` has no info fields; factory source-contract test omits `info`. Wire path/schemas match. | `openapi.py:8-18`, `specs/pingpong/contracts/openapi.yaml:2-4`, `sources.py:1021`, `spec/models.py:81-88`, `test_m01_remediation.py:562-591` | Carry source `info` metadata through normalization/render; inject into `openapi_source` and app metadata; assert `contract["info"] == raw["info"]` in factory test; avoid hardcoded `${service_name} API`. |
| **Self-referential contract verification** | **Confirmed (`NEW-06`)**: runtime test compares `app.openapi()` with the same `OPENAPI_CONTRACT` constant imported into the app; doesn't call `/openapi.json` or compare raw source; app relies on private `app.openapi_schema`/`_openapi_routes_version`; mutation removes private wiring. | `test_runtime_surfaces.py:522-524` (import at `:18`), `app.py:219-220`; FastAPI private attrs present in 0.168.5 but not public | Serve canonical doc via public override/custom endpoint; test actual HTTP `/openapi.json` response against independent canonical fixture rendered separately from raw source; remove private cache assignment; mutation/metadata drift must fail. |

---

## 5. Systemic causes, gate-escape synthesis, and remediation strategy

### 5.1 Shared systemic root causes

1. **Request/worker lifecycle is not modeled separately from Kafka I/O.** `NEW-01` and `NEW-02` show that synchronous handlers and a single unsupervised poll thread carry operational availability state without isolation or supervision. The M01 remediation correctly added per-record callback state, but left the process-level failure modes (worker exhaustion, poller death) outside the deterministic test model.
2. **Contract and policy claims are broader than executable checks.**
   - `NEW-03`: business field limit is treated as resource limit; no request-level ASGI/ingress bound.
   - `NEW-04`: readiness checks individual metadata calls, not overall caller budget or read-only invariant.
   - `NEW-05`: metric name/semantics and log/correlation contract are not asserted; test helper even monkeypatches metric away.
   - `NEW-06`: source `info` metadata is dropped and tests compare an object to itself; factory test omits `info`.
   - `M01-F05`: oracle checks existence, not cardinality; fake count is mistaken for broker observation.
   - `NEW-08`: documentation claims endpoint redaction for logs that bypass the structured logger.
3. **Operational configuration/templates were validated only on the happy path.** G7/G8 healthy broker/smoke, fast metadata, auto-create enabled, and one-at-a-time requests masked `NEW-01`/`NEW-03`/`NEW-04`/`M01-F05`; G9 checked metric series presence, not semantics/cardinality of failure categories. Conversely, `NEW-07` was asserted from source without checking that G7 itself already uses random non-default `KAFKA_HOST_PORT` and passed—showing source-review can produce false positives when live evidence directly contradicts it.
4. **Model-writable domain quality is outside shared protected files.** `NEW-09a/b` are real but localized to R1/R2 writable domain code; they do not justify a shared-generator root-cause label and should be addressed by domain validation guidance/tests rather than ratchet lessons applied to `render.sources`. Their existence also shows schema-only tests don't enforce semantic documentation or parser strictness.

### 5.2 Gate escape summary (why G1–G9 stayed green)

| Gate | What it currently proves | What it did not catch |
| --- | --- | --- |
| G1–G2 spec/plan | Spec validity/planning | Semantic timestamp docs, model implementation choices |
| G3 static quality | Format, lint, types, architecture imports | Runtime concurrency, poller failure, body limits, log format of native library, semantic doc claims |
| G4 unit tests | Model-authored domain/use-case tests | Missing boundary tests (`NEW-09b`), semantic test naming (`NEW-09a`), shared adapter failure modes |
| G5 integration tests | Happy path contract + generated runtime fake tests with required nodes | Worker starvation/concurrency, poller exception, oversized/streamed bodies, readiness timing/side effects, late-ack metric, log correlation, OpenAPI `info`/HTTP response, duplicate broker record count (`M01-F05`) |
| G6 image build | Image build | Runtime boundary/logging behaviors |
| G7 deploy/ready | Healthy Compose startup, ready endpoint on fast local broker; **does** exercise random `KAFKA_HOST_PORT` | Slow metadata deadline, auto-create-disabled/provisioning, probe starvation under publish load; also shows `NEW-07` did not reproduce |
| G8 smoke | HTTP smoke + event emitted | Duplicate broker records, oversized bodies, failure taxonomy |
| G9 observability | Metric series/dashboard presence | Metric semantics (late ack), bounded failure categories, log correlation/trace ID, native stderr redaction |

### 5.3 Recommended remediation sequencing (verify each claimed fix first)

1. **`NEW-02` poller supervision + `NEW-05` outcome logging/metrics** — tightly coupled in Kafka adapter/HTTP error path; add failure state, callback-side ack metric, bounded reason/trace logging, readiness integration.
2. **`NEW-01` bounded publish concurrency + async/nonblocking probes with isolated readiness executor** — resolve High/Medium severity with second-opinion review; do not mistake `async def` for nonblocking.
3. **`NEW-04` single readiness deadline + read-only metadata + explicit topic provisioning** — include Compose auto-create-off and K8s provisioning/documentation.
4. **`NEW-03` pre-parse streaming byte limit + validation error cap + contract/documentation and service-derived budget**.
5. **`NEW-06` source OpenAPI `info` preservation + public serving override + independent HTTP oracle**.
6. **`M01-F05` broker exactly-one oracle + deterministic duplicate detection test**.
7. **`NEW-08` librdkafka logging policy** — prefer redaction via supported callback or narrow documentation to observed behavior; verify with induced connection failure.
8. **`NEW-09a/b` model-quality guidance/tests** — high-level instructions/semantic examples; no shared ratchet defect claim.
9. **`NEW-07` no defect fix** unless a reproduction is found; optionally harden healthcheck to internal listener with live verification, preserving G7 non-default-port coverage.

Each remediation must add both (a) a generated behavior test (prefer deterministic fakes for failure injection, plus real-broker/Compose where the property is broker/deployment-specific), and (b) a factory mutation/regression test proving the new node fails when the defect is reintroduced. Add new nodes to `gates/runner.py:_FACTORY_CONTRACT_TEST_NODES` so G5 fails when missing/skipped/failing, and register corresponding ratchet lessons with production symbols + passing test nodes. Test both PingPong and EchoChain renders (and a synthetic service where capability variants matter such as consumer-only or different message bounds).

---

## 6. Evidence and verification log

Read-only checks performed for this RCA:

- Read all three reviews, failure registry, acceptance records, before/after, limitations, M01 remediation root-cause/enforcement/findings, and the nine named retained workspace source/test/config files (protected code verified byte-identical).
- Hash check: recomputed SHA-256 of all 40 protected files in each of the three workspaces; all matched `.factory/protected_manifest.json` and each other. Combined protected-set digest: `sha256:44dd4ece...`; relevant-subset digest: `sha256:ee39fbfb...`.
- Framework probe: FastAPI 0.168.5 / Starlette 1.11.2; `anyio.to_thread` default limiter total tokens = **40**; FastAPI private `_openapi_routes_version` / `router._get_routes_version` exist in this version but remain private.
- Python parser probe on R2 workspace: `normalize_timestamp` accepted space separator, compact basic format, and `X` separator (all normalized to UTC `Z`), confirming over-broad ISO parsing contradicting RFC 3339 docstring.
- Native logging probe with confluent-kafka 2.16.2: connection failure emitted librdkafka stderr lines containing `127.0.0.1:65534/bootstrap` and `Connect to ipv4#127.0.0.1:65534 failed`, outside structlog/JSON.
- Retained G7 evidence review: all three runs used non-default random `KAFKA_HOST_PORT` (observed published ports 44841 / 48433 / 37145), Kafka container reported `healthy`, API started, and G7/G8 passed — contradicting R3's `NEW-07` claim. R2 `G7.json` itself was not present in the retained evidence subset inspected, but its `G7-compose_ps.log` and `G7-ready.log` exist and show healthy composition; R1/R3 `G7.json` explicitly pass.
- No production/factory code, generated workspace, or historical evidence was modified.

## 7. Open items / residual uncertainty

- `NEW-01` severity remains disputed (R2 High vs R1/R3 Medium) on identical protected code; second-opinion inter-rater review is required before final acceptance/priority decisions.
- None of the runtime findings were exercised with live load/fault injection in retained evidence; they are source/framework-probe verified. Before claiming remediation complete, implement deterministic generated tests plus any needed live Compose/Kafka checks (especially readiness deadline under auto-create disabled and exactly-one broker observation).
- `NEW-07` is recorded as contradicted; if any operator still wants internal-listener health probing, verify it live inside the broker container before adopting (DNS/service-name and Kafka client behavior inside container).
- `NEW-09a/b` are model-specific; any future factory prompt/guidance changes should be validated against both model implementations without misattributing them to the shared protected generator.
