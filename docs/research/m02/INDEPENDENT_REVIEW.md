# M02 Independent Review Disposition

Five independent reviews were run in parallel in fresh isolated contexts on the
uncommitted M02 branch changes, covering the required directions. Reviewers did not
share mutable context or edit files. Model families: one `final-reviewer` (openai
family) for concurrency/reliability; four `scoped-reviewer` (opencode-go deepseek family)
for security/resource boundaries, verification/test quality, architecture/maintainability
and acceptance methodology.

| Direction | Reviewer | Result before remediation |
| --- | --- | --- |
| Concurrency & reliability | final-reviewer (openai) | 6 P2/P3 issues: poller fail interleaving, shutdown before cancelled worker, admission timeout 0 rejects idle, Unicode body headroom, native Kafka logger bypass, GET smoke boundary test; readiness future traceback |
| Security & resource boundaries | scoped-reviewer | High: native librdkafka stderr bypass; Medium: escaped astral Unicode headroom, consumed-topic classification; Low/Medium Compose env pass-through; Low early 413 connection handling |
| Verification & test quality | scoped-reviewer | Blocker: stale template manifest after template edits; Medium: log correlation not captured/mutation weak, logging test bypassed configure_logging, invalid Content-Length weak, fake window deadline; Low compose YAML/mutations, missing docs, boundary proof doc, echo consumer broker coverage |
| Architecture & maintainability | scoped-reviewer | Critical: `openapi_info` broke approval digest verification; Medium: nested/array body bound fallback; Low readiness setting not passed, duplicate reason allowlist |
| Acceptance methodology | scoped-reviewer | Medium: amplification denominator misstated, calibration overclaim/fixture leading, confidence undefined for special classifications, adjudication reproduction overstatement, economics docs inconsistency; Low CAF label, PoC coverage/provenance, next protocol replication, broken doc links, calibration limitations missing |

## Disposition (all confirmed issues fixed; one rejected)

- **Fixed:** approval digest canonicalization excludes presentation-only `openapi_info`
  consistently in `spec/models.py` and `approvals.py` (real-run approval digest tests pass).
- **Fixed:** poller failure check moved under pending lock and re-checked after produce;
  pending waiters cannot slip past a failed poller.
- **Fixed:** publish gate shutdown waits for active workers before publisher flush; app
  lifespan uses async `aclose`; cancellation regression node added.
- **Fixed:** publish admission timeout must be `> 0`; readiness setting passed to
  `ping(timeout=...)` when supported; timed-out readiness future exceptions consumed.
- **Fixed:** request body bound recursively budgets bounded nested objects/arrays, escaped
  property names and 12-byte surrogate-pair worst case, clamps settings upper bound;
  runtime test accepts valid astral-escaped field; boundary 256/257 and invalid
  Content-Length behavior covered; early 413 sends `Connection: close`.
- **Fixed:** native librdkafka diagnostics pass a `confluent_kafka` Python logger to
  Producer/AdminClient/Consumer; generated logging installs filter and redacting
  formatter on root handlers; runtime test exercises `configure_logging` path; mutation
  removing installation fails.
- **Fixed:** publish failure reason allowlist centralized in metrics module; log capture
  node verifies `event_publish_failed` contains reason and response `trace_id`; mutation
  drops log fields and fails.
- **Fixed:** testing quality items: template manifest/version/digests regenerated;
  invalid Content-Length uses small valid body success plus oversized rejection; fake
  observation-clock poll respects timeout and tests duplicates outside window; Compose
  YAML parsed and auto-create/init mutations covered; generated contract docstring and
  architecture template document finite-window proof boundary; real-broker test covers
  pingpong HTTP and echo-chain consumer contract paths; doc links completed by this file
  and `VERIFICATION.md`.
- **Fixed:** Compose passes configured limits/SASL variables via interpolation defaults.
- **Fixed methodology docs:** amplification denominator corrected to
  `(input + cache_read)/input` and 66.8% prompt-volume comparison; calibration report
  limitations/overclaim corrected; rubric v2.0.1 clarifies confidence for special
  classifications; adjudication reproduction wording corrected (A1/A2 80-publish 3 s
  timeouts; A3/primary 40-publish >0.5–1 s blocking + source proof); Workstream E
  reconciles historical 2/3 provisional accepted vs adjudicated 0/3 and zero-denominator
  CJRA; canonical `caf` vs `caf_proxy` labels separated; PoC extended with path
  traversal/missing artifact/corrupt record/incomplete scan/symlink/missing dependency/
  provenance tampering cases and emits `inherited_unverified` provenance without copying
  severity; ADR PoC-status wording updated; next protocol predeclares ≥2 same-family +
  ≥1 cross-family reviews per service; calibration caveats added to limitations.
- **Rejected with evidence:** security reviewer's claim that consumed topics are
  misclassified: for `echo-chain` the spec explicitly requires both `echo.requested`
  (published by the HTTP API) and `echo.completed` (published by consumer) as service
  output topics; explicit provisioning and readiness of both is consistent with the
  spec and M01 topic coverage test. No change made.

## Primary verification

After remediation, M02 non-docker remediation/regression tests, full `make check`
(1314 passed, 24 deselected), `make ratchet` (149 passed, 41 lessons, 92 nodes),
broker-backed real-broker test (including echo consumer) and published scan were rerun.
During final `make eval`, two additional integration regressions were found and fixed:
generated HTTP/app import ordering failed G3 ruff check, and repair-prompt gate
normalization did not scrub dynamic memory addresses/32-hex trace ids in failure
excerpts, so resumed verifier-repair prompts could cache-conflict; `_normalize_prompt_gate_line`
now normalizes `<address>` and `<id>` and has a regression test. Also generated runtime
test host fixtures were changed to non-private-looking example hostnames so published
artifact sensitive scans stay clean. See `VERIFICATION.md` for exact commands/results.
Independent review is not counted as quality proof by reviewer count; it was used to
find and resolve concrete defects before acceptance was finalized.
