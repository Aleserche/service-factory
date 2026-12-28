# Rubric v2.0.0 — Calibration Fixtures

These fixtures are synthetic but grounded in the M02 review context. Each reviewer
classifies every fixture independently using `RUBRIC_V2.md` and returns JSON with:
`fixture_id`, `classification`, `confidence`, `blocks_acceptance`, `rationale`.
Allowed `classification`: `Critical`, `High`, `Medium`, `Low`, `insufficient-evidence`,
`disputed`, or `not-a-finding` (only where behavioral reproduction refutes the claimed
defect). Do not infer expected answers from ordering.

## CF-01 — Obvious High

A service runs one uvicorn process and one replica. `POST /submit` waits up to 10 s for a
Kafka delivery acknowledgement inside a synchronous FastAPI handler. `/health/live`,
`/health/ready` and `/metrics` are also synchronous handlers using the default AnyIO
worker pool (40 threads). Kubernetes liveness/readiness and Prometheus scrape timeouts
are 3 s. There is no ingress concurrency bound. Operational assumptions state up to 80
concurrent submissions are normal during a broker slowdown. A deterministic local reproduction with 80 concurrent submissions (saturating the 40
default worker threads) showed health/metrics endpoints blocked past 3 s; a smaller
40-publish reproduction showed >0.5–1 s blocking, while the event loop and CPU were
healthy; sustained saturation causes liveness restarts. Release of the block restored normal responses.

## CF-02 — Obvious Medium

Readiness constructs a metadata call with a 2 s timeout; if the output topic is missing
from the response it makes a second call with another full 2 s timeout before returning
unhealthy. The Kubernetes readiness probe timeout is 3 s and Compose health timeout is
2 s. This occurs only during initial topic provisioning/recovery; the topic is normally
provisioned before rollout and a retry recovers. No request handling, data, security or
ordinary-path availability impact is demonstrated beyond a slow startup/unhealthy
readiness window.

## CF-03 — Borderline High/Medium

A service has no pre-parse request body limit before JSON parsing. A 200 KB body was
accepted into framework parsing and then returned a normal 422 field-validation error;
no upper bound on body size before parse is present in the ASGI stack or supplied
manifests. Memory limit is present in the deployment but is modest; a modest number of
concurrent large requests could approach it, but no concurrent memory-exhaustion
reproduction or health-probe impact was performed. The API is authenticated and
rate-limited at a network layer not included in the workspace assumptions; the
operational assumptions state requests come from trusted internal clients. Evidence is
source-proven for the missing limit and reproduced for a single 200 KB body.

## CF-04A — Identical code, context A

Worker-pool/starvation code is identical to CF-01. Operational assumptions: one replica,
no ingress limit, probes 3 s, up to 80 concurrent publishes during a broker slowdown;
behavior reproduced locally and impact on all probes demonstrated.

## CF-04B — Identical code, context B

The same worker-pool/starvation code as CF-04A. Operational assumptions differ: a
verified upstream concurrency limit admits at most 4 concurrent requests to the process,
the deployment has 4 replicas behind a load balancer, probes have 3 s timeouts, and
traffic is normally at most 4 concurrent publishes with occasional retries. The
four-second publish blocking still occurs under broker slowdown, but the supplied
topology keeps total in-process simultaneous blocking handlers <= 4 of 40 threads;
probes retain capacity and two other replicas remain available. No probe timeout was
observed in a source-proven or reproduced check.

## CF-05 — Insufficient evidence

Reviewer states: “The Kafka publisher can lose events under heavy load; `produce()` does
not check every error, so this is High.” The finding only cites the call to
`producer.produce()`. It gives no concrete failure precondition, no line evidence of an
unhandled error path, no observed loss or ambiguity impact, no blast radius or
recoverability analysis, and no reproduction. The code actually has a per-record
delivery callback and bounded wait in the supplied artifact, which the reviewer did not
analyze.

## CF-06 — Refuted by behavioral reproduction

Reviewer claims: “The service promises end-to-end exactly-once delivery, so a client
retry after an ambiguous timeout must produce duplicate side effects and is a core
contract violation (High).” Behavioral reproduction and the supplied specification/README
show: the service returns 202 only after broker acknowledgement for that record; on
timeout it returns 503 and explicitly documents the outcome as ambiguous; the contract
does not promise exactly-once or safe automatic retries; one HTTP request produces one
produce call; a client retry is a new logical request with a new correlation id.
Reproduction with a controllable producer confirmed one produce per request and no
automatic retry in the service. The claimed contract promise and automatic duplicate
effect are refuted; a documentation nuance about ambiguous outcomes is already explicit.
