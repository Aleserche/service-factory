# M02 Known Limitations and Residual Risks

- **No new live generation attempts** were run; M02 fixes are verified deterministically,
  with generated runtime tests, targeted mutations and one real-broker contract test.
  Acceptance of future live services is not claimed until the next controlled benchmark.
- **Adjudication cohort size** is three M01 services with one shared finding and one
  operational context; adjudicated verdicts 0/3 depend on the recorded assumptions
  (single replica, 80 concurrent publishes during broker slowdown, 3 s probes, no
  ingress cap). Under different operational contexts severity can be Medium (rubric v2
  CF-04A/B); do not generalize High/Medium as intrinsic to code alone.
- **Historical/provisional results differ from adjudicated results:** original M01
  records remain 2/3 Accepted and unchanged; adjudicated view is 0/3. Neither is a
  production-readiness certificate.
- **Rubric calibration limits:** only two raters evaluated seven synthetic fixtures;
  fixture narratives were fairly leading; expected classifications were added to
  metadata after independent responses were fixed; the two raters came from different
  model families while the original M01 disagreement was within one model family, so
  within-model variance was not measured. Special-classification confidence semantics
  were clarified in v2.0.1. Agreement on fixtures does not prove future live-review
  agreement, and synthetic fixtures cannot replace evidence-based adjudication.
- **Review-strategy comparison not executed:** the three review architectures (full
  independent vs shared component + service-specific vs shared + service-specific +
  adjudication) remain a predeclared protocol; no measured savings or cost reduction
  is claimed. Adjudication reviewer tokens were not separately ledger-captured.
- **NEW-09a/b model-specific findings** remain residual Low issues in writable
  model-authored domain code (`ponged_at` comment semantics in R1; timestamp grammar
  in R2). M02 explicitly did not optimize generation prompts/context/routing; no
  factory-specific branch was added. Future acceptance may still see model-specific Low
  findings.
- **NEW-07 original claim was unconfirmed** by retained G7 evidence; the internal
  listener healthcheck and explicit topic provisioning are hardening, not proof that the
  original failure occurred.
- **Finite observation window:** real-broker exactly-one verification checks a bounded
  window (1.5 s after first match) within controlled offsets/correlation identity; it
  cannot prove absence of arbitrarily delayed future duplicates. Documented in generated
  test and architecture.
- **Real broker test environment:** single-node KRaft `apache/kafka:4.3.2`, one partition
  by default in testcontainer; generated `_capture_end_offsets` iterates partitions, but
  multi-partition live broker behavior was not separately benchmarked in M02.
- **Review reuse PoC** is a deterministic identity/negative-case model, not an integrated
  acceptance cache; threat model residual risks (compromised reviewer/tooling,
  prompt/rubric tampering outside identity, availability of trusted timestamp) remain
  research items and require owner approval before production use.
- **Economics:** actual billed charges, approved reviewer tariffs, deterministic
  verification compute cost, adjudication token cost capture and human review effort
  remain unavailable; session-reported `$0.0` is not evidence of free inference. Only
  generation usage/estimated cost and measured M01 reviewer tokens/time are available;
  hypothetical reuse savings are not measured results.
- **G5/generated tests** are protected by manifest but same-user malicious code is not
  an OS sandbox (existing limitation).
- **Compose provisioning** adds `kafka-init` and disables auto-create; Docker Compose
  runtime path was not subjected to a full live gate in M02 (full `make check` non-docker
  tests and broker-backed contract test passed; full docker suite/kubernetes cluster
  deployment were not run except the broker test).
