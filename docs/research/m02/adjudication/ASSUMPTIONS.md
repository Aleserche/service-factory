# Operational assumptions for independent severity adjudication

Scope: evaluate the HTTP publish / Kafka acknowledgement / health-endpoint worker
capacity behavior in the supplied anonymous service snapshot. Use only the supplied
workspace, specification contracts and rubric. Do not inspect any repository, run store,
previous review, or experiment mapping. Do not modify the artifact. You may copy it to a
temporary location and run non-mutating analysis or deterministic local reproductions.

Deployment and runtime assumptions (identical for every reviewer):

1. The service is deployed as a single replica in Kubernetes using the supplied manifest.
   Readiness probe: GET /health/ready, timeoutSeconds=3, periodSeconds=10,
   failureThreshold=6. Liveness probe: GET /health/live, timeoutSeconds=3,
   periodSeconds=15, failureThreshold=3. Prometheus scrapes GET /metrics with a 3 s
   HTTP scrape timeout every 15 s. The Compose healthcheck also uses a 2 s HTTP timeout.
2. The service runs on a single Python process served by uvicorn with default framework
   concurrency (no extra uvicorn workers or tuned thread limits). The FastAPI/Starlette
   synchronous request handlers share the default AnyIO worker-thread limiter (40
   threads in the standard AnyIO default configuration).
3. Normal clients may issue up to 80 concurrent POST /ping requests for the duration of
   a broker degradation; retries are possible after timeouts. A broker degradation can
   delay delivery acknowledgements beyond the service's 10 s delivery timeout while the
   Kafka TCP connection and metadata lookups may still be slow or intermittently
   responsive. Alternatively, the broker can become slow enough that metadata is stale
   or slow, or unavailable.
4. The process event loop, CPU and memory are otherwise healthy; there is no upstream
   concurrency limiter in front of the service in the supplied manifests.
5. The service contract is that a 202 means the pong event was acknowledged by Kafka;
   a timeout/503 is ambiguous (the record may or may not have been accepted). No
   exactly-once end-to-end promise is made.
6. You may reproduce behavior locally with deterministic fakes (for example a blocking
   publisher and concurrent ASGI/HTTP requests) if Docker/Kafka are unavailable. Record
   whether a claim is source-proven, reproduced locally, or unverified.

Deliverable: write your independent review to the path assigned by the caller using the
same severity scale and evidence rules as the rubric. Include explicitly:

- Failure mechanism
- Preconditions (operational, not merely theoretical)
- Exploitability or operational likelihood
- Impact (including blast radius and recoverability)
- Severity (Critical / High / Medium / Low) and confidence
- Evidence (file:line and any reproducible command/result)
- Unverified assumptions
- Whether the finding blocks acceptance under the rubric rule

Do not discuss or infer any prior reviewer's severity or score.
