# Root Cause Analysis

## Shared origin

All three services were produced by the same protected golden-path generator. The
reviewed Kafka adapter, bootstrap and metrics files were byte-identical across S1–S3
and matched the factory templates/source builders. The six High confirmations are
therefore **two generator-output defects**, not six independent model mistakes. The
remediation fixes the factory; no generated service workspace was edited manually.

There is no repository `AGENTS.md`. The operative constraints were read from
`README.md`, `docs/engineering-guide.md`, `REVIEW.md`, `ratchet/lessons.yaml` and the
existing protected-file/gate implementation.

## Systemic causes

1. **Execution correctness was not represented as an executable contract.** The
   generated adapter encoded a local happy path (`produce` + producer-wide `flush`) but
   no per-record delivery state machine. Generated tests asserted observable output
   presence, not the ordering property required by the contract: HTTP 202 only after a
   positive acknowledgement of the corresponding record.
   - Failed layer: generated runtime adapter and verifier oracle.
   - Gate escape: G5's single required node began consuming after HTTP completion and
     returned on the first matching record; no concurrent/delayed callback scenario.

2. **Observability label domains were open sets.** Route and method values came from
   untrusted request attributes. Metric gates checked that known series existed, not
   that label domains were finite.
   - Failed layer: generated HTTP middleware / metrics module.
   - Gate escape: no cardinality or raw-input assertion.

3. **Readiness and served-contract claims were broader than their checks.** Readiness
   proved only broker metadata access, and FastAPI OpenAPI was treated as equivalent to
   the supplied contract despite simplified models. Gate evidence validated runtime
   responses but not the operational readiness or served schema claims.
   - Failed layer: generated adapter readiness and HTTP contract surface.
   - Gate escape: healthy-path checks and response-level contract checks.

4. **Generated artifacts duplicated or over-included contract and deployment surfaces.**
   DoD data was embedded in the test while also rendered as a fixture; consumer
   surfaces were emitted for producer-only services; configuration examples and
   documentation did not match actual startup/deployment requirements.
   - Failed layer: renderer/template capability gating and generated documentation.
   - Gate escape: deterministic copies agreed initially; unused surfaces are not
     failures by themselves; docs and build-context rules were untested.

5. **Factory ownership of critical checks was insufficiently explicit.** The only
   required G5 node was the generated contract node. There were no required
   factory-owned adapter-level behavioral tests for delivery semantics, metric label
   bounds or readiness readiness. The verifier could pass while the central
   publish-before-202 property was unproven.
   - Failed layer: verifier gate requirements.
   - Gate escape: gate criteria required at least one schema/HTTP/Kafka test and one
     exact node, not the specific failure-class checks.

## Why the existing gates passed

| Gate evidence | What it established | What it did not establish |
| --- | --- | --- |
| G3 static quality | Formatting, lint, types, architecture imports | Runtime acknowledgement ordering or label bounds |
| G4 unit tests | Builder-selected domain/use-case tests | Real Kafka adapter concurrency and failure paths |
| G5 integration tests | One matching event after a successful HTTP call; problem shapes | Per-record acknowledgement before 202, delayed/failed delivery, concurrency, duplicate records |
| G6 build | Image can be built | That a populated `.env` is excluded from the build context |
| G7/G8 deploy/smoke | Healthy path works on a prepared broker | Missing output-topic readiness behavior |
| G9 observability | Some expected series/dashboard data | Finite label cardinality, unhandled-500 recording, served OpenAPI fidelity |
| Independent review | Found the defects | Was not an executable constraint inside the factory |

The remediation converts each confirmed failure class into an executable factory
constraint rather than adding prompt instructions. The old M01 reviews remain the
evidence of the original failure state.
