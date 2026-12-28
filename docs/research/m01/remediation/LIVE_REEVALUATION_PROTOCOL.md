# Live Re-Evaluation Protocol (Prepared, Not Run)

This protocol is ready to execute only after separate owner approval. No provider call
is made by preparing or merging this document.

## Frozen inputs

Before the first run, record and freeze:

1. **Factory Git SHA** and branch/tag (full commit SHA, clean working tree).
2. **Specification and contract digests**: spec digest plus SHA-256 of
   `specs/pingpong/spec.yaml`, `specs/pingpong/contracts/openapi.yaml`,
   `specs/pingpong/contracts/events.yaml`.
3. **Template manifest digest** and template version (`0.3.0` at the time of writing).
4. **Configuration digest**: full `config/factory.toml`, live limits config and factory
   version.
5. **Model/provider versions and settings** for the same three models:
   Muse Ember 1.1, DeepSeek V4.1 Flash 1214, Hy4.1 Flash. Record exact model identifiers,
   provider endpoints/regions, reasoning settings, temperature/limits and retry policy.
6. **Pricing catalog version/digest**; record that no cost-per-accepted figure is valid
   when coverage is insufficient or the Accepted count is zero.
7. **Fixed limits**: iteration/repair/tool/wall-clock token and cost limits, run count
   and per-run budget.
8. **Rubric**: the unchanged M01 `RUBRIC.md` digest and acceptance threshold
   (overall >= 7.0, no Critical/High, no unresolved core contract violation).

The factory code, prompts, templates, gates, ratchet rules, rubric and configuration
must not change during the series.

## Execution

1. Obtain fresh human approval for the series and exact budget/model list.
2. Start from the frozen factory SHA and clean workspace.
3. Run the same three models against the same PingPong specification, with no manual
   generated-code edits and no hand-selected successful attempts.
4. Record every attempt, including failures, rejected runs, infrastructure failures,
   provider errors, protected-file violations, token usage, wall time and cost evidence.
5. Capture the workspace snapshot digest for each run before review.
6. Preserve run IDs, approvals, gate evidence, metrics, traces and attempt accounting.

## Independent blinded review

1. Strip run metadata and model identifiers from each snapshot copy.
2. Review each snapshot in a fresh isolated reviewer context using the unchanged M01
   rubric and PingPong spec/contracts.
3. Fix the verdict before revealing labels/model mapping.
4. A second independent reviewer should sample or review disagreements; record
   inter-rater limitations if only one reviewer is available.
5. Do not use implementation conclusions or remediation claims as review evidence.

## Acceptance records

Each acceptance record must bind the verdict to the digest of the reviewed artifact
snapshot, the rubric digest, reviewer identity/context, decision date, run ID and the
explicit rule outcome. Store records outside the factory defaults as with M01.

Acceptance threshold is not lowered. Cost per Accepted Service is computed only when
expense coverage is sufficient and the number of Accepted services is non-zero; if the
denominator is zero or coverage is partial, publish `unavailable` with the reason.

## Early termination / invalidation

- If a blocking defect in the frozen factory, rubric, pricing catalog or environment is
  discovered, stop the series.
- Document whether the partial series is invalidated or retained under a pre-declared
  rule; never silently change the factory mid-series.
- Failed attempts remain in the record and count in the attempt denominator.
- If the factory must change after a blocking defect, start a new frozen series; do not
  combine results from different factory SHAs.

## Reporting

Report separately:

- remediation implementation complete;
- deterministic verification passed;
- live re-evaluation pending/in progress/completed;
- independent review outcome;
- quality acceptance established or not established.

Original M01 service verdicts remain Rejected and are not replaced by this protocol.
