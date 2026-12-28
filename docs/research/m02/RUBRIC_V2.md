# M02 Service Quality Rubric — Version 2.0.1

Status: proposed calibration rubric for M02 and future live experiments. The
historical M01 rubric (`docs/research/m01/RUBRIC.md`, SHA-256
`sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f`) remains
unchanged. Scores or verdicts produced under different rubric versions are not directly
comparable without stating the methodology difference.

This rubric does **not** lower the acceptance threshold. It makes severity depend on
proven impact under stated operational preconditions and defines evidence and dispute
handling so independent reviewers converge on the same classification.

## Reviewer boundaries and evidence contract

Review only the supplied anonymous workspace, the service specification/contracts, the
operational assumptions and this rubric. Do not inspect the repository, other runs,
previous reviews or model identity. Read-only: do not modify source; non-mutating local
reproductions are allowed when Docker/Kafka/deployment infrastructure is not available.

Every finding must state:

- **Severity:** Critical / High / Medium / Low (or `insufficient-evidence` / `disputed`).
- **Location and evidence:** workspace-relative `file:line` plus observed code or
  reproduction command/result (`source-proven`, `reproduced`, or `unverified`).
- **Failure mechanism:** the concrete causal chain from input/failure to impact.
- **Preconditions:** operational conditions required (load, probes, topology, broker
  state, configuration, timing). “Under sufficient load” is not a precondition unless a
  numeric or bounded condition is given.
- **Operational likelihood / exploitability:** realistic exposure given the supplied
  deployment and assumptions; why it is reachable.
- **Impact and blast radius:** what fails, how much of the service/tenant/data/contract
  is affected, and whether the effect is local, replica-wide or cascading.
- **Recoverability:** automatic recovery, operator workaround, restart requirement, or
  permanent/unrecoverable effect.
- **Confidence:** High (source-proven and/or reproduced, assumptions bounded), Medium
  (sound source analysis with some unverified runtime behavior), Low (speculative).
- **Unverified assumptions:** explicitly listed.
- **Verdict effect:** whether the finding blocks acceptance under the threshold rule.

A finding without evidence is not a valid finding. Missing required evidence yields
`insufficient-evidence`, not a guessed High/Medium severity.

## Severity definitions

Severity is determined by proven impact under the applicable operational assumptions,
not by reviewer intuition, code location, or the mere presence of a risky pattern.

### Critical

One or more of the following is proven on the supplied contract/deployment:

- **Core contract violation** that makes the service unusable for its intended
  purpose, or systematically returns a wrong result/status on the ordinary path.
- **Security boundary violation** with unauthorized access, execution, credential/secret
  disclosure, or trust-boundary bypass.
- **Data loss, corruption, or duplicate side effects** violating the contract on the
  ordinary path or under realistic failure/retry.
- **Availability loss** that takes the service fully down or into an unrecoverable
  restart loop on the ordinary path, with no reasonable workaround.

### High

A serious defect proven under realistic operational preconditions where impact is
material but bounded short of Critical:

- **Core contract violation** on a normal path that is not device/system-wide, e.g. a
  required status/schema/envelope/key/error behavior is wrong for normal requests.
- **Availability degradation or resource exhaustion** that demonstrably affects health,
  readiness, liveness, probes, metrics, or a material share of legitimate requests
  under stated, reachable load/broker degradation, with no reasonable in-service
  workaround; cascading restarts or blind observability count as material.
- **Security/resource boundary defect** allowing bounded abuse (for example unbounded
  pre-parse body processing) without proven secret disclosure or full compromise.
- **Data-integrity or duplicate-effect risk** that is material under realistic failure
  paths but not proven on the ordinary path.
- **Operational failure** that leaves the service falsely healthy, falsely reports delivery
  outcomes without prompt failure/readiness change, or requires process restart with
  user-visible loss.

High requires **High confidence** and source-proven or reproduced evidence of the
mechanism and the material impact under the stated preconditions. A High finding blocks
acceptance under the unchanged verdict rule.

### Medium

A real defect, material test/design weakness, or bounded degradation with all of:

- a reasonable workaround, or reachable only under narrower/unlikely preconditions, or
  limited blast radius/recoverability (e.g. one feature, non-critical telemetry gap,
  degraded diagnostic quality);
- evidence is sufficient to establish the mechanism but not a material normal-path
  outage/data/security impact.

Medium does not block acceptance by itself, but unresolved Medium findings must be
reported and should produce a remediation/ratchet obligation.

### Low

A minor quality, documentation, maintainability, or low-impact observability issue with
no demonstrated material functional, availability, security or data impact.

### Special classifications

- **insufficient-evidence:** the finding lacks required evidence, preconditions or
  a demonstrated impact chain. Reviewers must not promote it to High to force
  remediation; request evidence or reproduction. A finding that remains
  insufficient-evidence cannot be counted as a confirmed blocker.
- **disputed:** independent reviewers disagree on severity and adjudication cannot
  resolve it from evidence. Record original positions and the disputed status; do not
  silently majority-vote. A disputed High/Medium finding blocks acceptance until
  adjudicated if the claimed impact would meet the High threshold.

For `insufficient-evidence` and `not-a-finding`, confidence describes confidence in the
classification/evidence-gap or refutation judgment, not a severity confidence. Either
High or Low confidence can accompany the same non-severity classification; such
confidence differences do not change the verdict or acceptance effect.

## Impact taxonomy

- **Core contract violation:** violation of declared HTTP status/payload/media
  type/validation/correlation/idempotency/delivery-acknowledgement semantics on the
  ordinary path or declared failure mode.
- **Availability degradation:** measurable loss of liveness/readiness/metrics or
  successful-request capacity under stated load, including probe starvation, worker-pool
  exhaustion, restart loops and bounded-admission failure.
- **Resource exhaustion:** unbounded memory/thread/queue/body/CPU growth reachable from
  an external input or dependency failure; classify by proven impact and whether
  probes/other requests are affected.
- **Security boundary violation:** crossing a declared trust boundary, leaking secrets,
  executing or writing outside allowed scope, or bypassing authentication/authorization
  (none is assumed if the contract excludes it).
- **Data loss or duplicate side effects:** loss/corruption of accepted data or emitting
  more than the contract permits for one logical operation; distinguish broker-side
  idempotence from end-to-end exactly-once promises.
- **Operational failure:** deployment/probe/health/log/metrics behavior that misleads
  operators or turns a dependency degradation into a larger outage.

## Confidence and evidence requirements

| Confidence | Minimum evidence |
| --- | --- |
| High | Exact source path/lines establishing the causal chain, preconditions quantified or bounded, and either deterministic reproduction or a complete source-proven argument under supplied topology; unverified assumptions do not control the severity conclusion. |
| Medium | Source evidence establishes mechanism but a key runtime/topology assumption is unverified; severity must be capped at the impact that does not depend on the unverified assumption. |
| Low | Hypothesis or incomplete path; cannot independently support High/Medium severity without reproduction/evidence. |

Severity of High requires High confidence. If the mechanism is real but confidence is
Medium and the unverified assumption is what makes impact material, classify
`insufficient-evidence` or the lower supported severity and list the missing evidence.

## Severity context sensitivity

Identical code can have different severity under different operational contexts. Review
the supplied operational assumptions (replicas, load, probe budgets, ingress bounds,
broker topology, trusted network, callback concurrency caps). For example, a
worker-pool starvation defect may be High with a single replica, no admission bound and
three-second probes under stated load, but Medium where a bounded ingress/cap keeps
occupancy below the probe-starvation precondition and the residual impact is limited.
The evidence record must name the context used; severities must not be propagated across
services when the context differs.

## Verdict (unchanged threshold)

**Accepted** iff all of:

1. overall score (mean of six dimensions, rounded one decimal) >= 7.0;
2. no Critical or High findings (after adjudication where required);
3. no unresolved core contract violation.

Otherwise **Rejected**. Additional rubric requirements (evidence, confidence,
adjudication) do not lower this threshold.

## Dimensions and scoring anchors

Dimensions and 0–10 equal-weight scoring remain identical to the M01 rubric:
Functional fidelity; Correctness & robustness; Architecture & maintainability;
Security & observability; Test quality; Operability. Anchors: 9–10 excellent; 7–8
solid with minor issues; 5–6 notable gaps; below 5 unacceptable.

## Dispute resolution protocol

1. Independent reviewers receive the same anonymized artifact, rubric version,
   operational assumptions and evidence access; previous severities and scores are not
   disclosed before independent verdicts are fixed.
2. Preserve original reviews unchanged. Do not edit historical verdicts.
3. Adjudication reconciles evidence, not vote counts: compare mechanism, preconditions,
   impact chain, confidence and unverified assumptions; reproduce contested defects
   where feasible.
4. If evidence supports one classification under the rubric, publish an adjudicated
   record separately with rationale and recompute the verdict; if evidence remains
   insufficient or conflicting, mark `disputed` and keep both original positions.
5. Rubric changes are versioned (semantic version). Never compare scores/verdicts across
   rubric versions without naming the methodological difference.

## Required calibration fixtures

Calibration uses six fixture classes: obvious High, obvious Medium, borderline
High/Medium, identical code in different operational contexts, insufficient evidence,
and a finding refuted by behavioral reproduction. Independent reviewers classify them
before seeing expected answers; exact agreement and disagreement patterns are reported,
and calibration never replaces evidence-based adjudication of real findings.
