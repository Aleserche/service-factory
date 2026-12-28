# M02 Next Controlled Benchmark Protocol (prepared, not executed)

No live model calls are authorized by M02. This protocol is ready for separate owner
approval after M02 remediation/review/PR disposition.

## Objectives

1. Measure acceptance reliability of the M02 factory under frozen rubric v2.0.1 and
   calibrated severity rules.
2. Verify the confirmed shared findings (NEW-01…08 and M01-F05) no longer appear in
   generated workspaces, and new shared defects are captured without gate weakening.
3. Quantify adjudicated acceptance and economics (generation vs deterministic
   verification vs independent review vs adjudication), separating measured tokens/time
   from unavailable monetary cost if no approved reviewer tariff exists.
4. Compare review architectures with predeclared method (full independent review; shared
   component + service-specific; shared component + service-specific + adjudication)
   without claiming hypothetical reuse savings as measured until an experiment measures
   them.

## Preconditions and frozen manifest

- Freeze factory commit SHA, template manifest digest/version (`0.4.0`), spec/contracts
  digests, config digests, pricing catalog digest/version, rubric v2.0.1 digest, model
  IDs/endpoints/settings, limits, VM/runner/image digests and snapshot digests before
  first call.
- Predeclare sample size and attempt count (e.g. repeated attempts per model; include
  both serial and parallel arms if testing parallelism; no post-hoc model/budget
  changes). Record expected concurrency, VM resources, isolation IDs, cleanup criteria.
- Obtain explicit owner approval for generation budget/provider use and fresh human
  approval per run; no new paid providers or budget increase without approval.
- Choose fixture(s) (PingPong plus at least one different spec/fixture for held-out
  applicability; existing echo-chain scripted fixture can guide a non-live smoke but a
  live benchmark must predeclare fixture choice).

## Execution

1. Run generation attempts in isolated parallel/serial arms; collect provider usage,
   gates G1–G9, run IDs/workspaces, approval records, economics ledger, traces.
2. Run deterministic verification and broker-backed contract tests independently of
   builder tests; verify protected manifest integrity and gate reuse integrity.
3. Run independent service reviews in fresh isolated contexts under frozen rubric
   v2.0.1 with the same anonymized artifact, operational assumptions and no prior
   severity/scores. Predeclare at least **two independent reviews per service** from
   the same model family plus at least one cross-family review (or repeat reviews) so
   within-family reproducibility can be estimated; preserve original reviews unchanged.
   Record the predeclared reviewer count and model identities before unblinding.
4. Run blinded adjudication on any severity disagreement; publish original and
   adjudicated records separately; classify unresolved as `disputed`.
5. Compare review architectures only under the same artifact/assumptions/rubric and
   record measured token/time/compute usage; monetary cost unavailable without approved
   pricing catalog (never treat session $0.0 as free inference).

## Metrics and evidence

- Acceptance rate (reviewed, adjudicated), gate pass rate, failed attempt/repair/schema
  retry rates, quality dimension scores (not comparable across rubric versions unless
  methodology difference stated).
- Generation usage/cost (measured vs estimated vs unavailable), deterministic verification
  cost/time, review tokens/time/context amplification, adjudication overhead, human
  effort, total pipeline cost (or unavailable), Cost of Justified Reproducible
  Acceptance (CJRA) when monetary data approved.
- Shared finding recurrence, new findings, mutation sensitivity, protected-file/gate
  integrity, isolation/cleanup, infrastructure measurements.
- Publish historical evidence unchanged and new M02+ experiment evidence under
  `docs/research/` and `docs/live-runs/` with hashes, limitations and next steps.
