# M02 Acceptance Rubric Calibration Report

- **Rubric version:** v2.0.1 (`RUBRIC_V2.md`, SHA-256 `sha256:d3c11ad62e196080824a74cba8f2f4cc57f4edc6d01b682ec0515436fd29d2ad`). Independent calibration responses were collected against v2.0.0 content (SHA-256 `sha256:211baced7c986637b41d43953d6bb886970f761b4a9df6d02fd977c41a27f758`); v2.0.1 adds only the clarification of confidence semantics for `insufficient-evidence`/`not-a-finding` and does not change classifications, threshold, or verdicts.
- **Historical rubric:** M01 rubric v1 remains frozen and unchanged at SHA-256 `sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f`; no historical score/verdict is rewritten or compared without noting the version difference.
- **Acceptance threshold:** unchanged — overall mean >= 7.0, zero Critical/High findings, no unresolved core contract violation.
- **Fixtures:** `calibration/CALIBRATION_FIXTURES.md` SHA-256 `sha256:50ebcc9adfe6ea837675b176e071058820e68b3a8867b42fddb5721af47c6f29`; metadata `calibration/calibration-fixtures.json` now also records rubric-derived expected classifications added after responses were fixed. Seven fixture items cover obvious High, obvious Medium, borderline High/Medium, identical code in two operational contexts, insufficient evidence, and refuted-by-reproduction.
- **Independent reviewers:** two fresh isolated contexts with no access to expected answers or prior reviews: C1 (`final-reviewer`, openai family) and C2 (`scoped-reviewer`, opencode-go deepseek family). Responses preserved verbatim in `calibration/reviews/C1.json` (SHA-256 `sha256:ba686f31f44762a1b0f4c40b916f02fbf4d724f2b654631f016da2bd68204162`) and `C2.json` (SHA-256 `sha256:d441daa8b34df38500a6f75b59fd8836223c8436a531a8c6fd32c1ff1f79bc2a`).

## Rubric changes (v2.0.0; v2.0.1 clarification)

- Critical/High/Medium/Low are tied to proven impact and bounded operational preconditions; High requires High confidence and source-proven/reproduced mechanism plus material impact.
- Defines core contract violation, availability degradation, resource exhaustion, security boundary violation, data loss/duplicate side effects, operational failure, required evidence, confidence caps, context sensitivity, `insufficient-evidence`, `disputed`, and a 5-step evidence-based dispute/adjudication protocol.
- Severity is context-bound and not portable between services with different operational assumptions.
- Acceptance threshold is explicitly unchanged.

## Fixture outcomes

| Fixture class | CF | C1 classification / confidence | C2 classification / confidence | Agreement |
| --- | --- | --- | --- | --- |
| Obvious High | CF-01 | High / High | High / High | exact |
| Obvious Medium | CF-02 | Medium / High | Medium / High | exact |
| Borderline High/Medium | CF-03 | Medium / Medium | Medium / Medium | exact (both bounded Medium because material concurrent exhaustion was unverified) |
| Same code — context A | CF-04A | High / High | High / High | exact |
| Same code — context B (bounded ingress + replicas) | CF-04B | Medium / High | Medium / High | exact |
| Insufficient evidence | CF-05 | insufficient-evidence / Low | insufficient-evidence / High | classification exact; confidence differs |
| Refuted by reproduction | CF-06 | not-a-finding / High | not-a-finding / High | exact |

## Inter-rater agreement evidence

`calibration/AGREEMENT.json` records exact agreement and Cohen's kappa:

| Field | Exact pairs / items | Exact agreement | Cohen's kappa | Disagreements |
| --- | ---: | ---: | ---: | --- |
| Classification | 7/7 | 100.0% | 1.0 | none |
| Blocks acceptance | 7/7 | 100.0% | 1.0 | none |
| Confidence | 6/7 | 85.7% | 0.611 | CF-05 (Low vs High confidence) |

Interpretation and limitations: both raters converged on all seven classifications in
this small synthetic sample, including correctly changing severity between CF-04A and
CF-04B under different operational assumptions. Limitations: (a) only 2 raters and 7
leading fixture narratives; (b) the raters came from two different model families while
M01's original High/Medium disagreement was within one model family (`openai/gpt-6.2-sol`),
so this calibration does not measure within-model reviewer variance; (c) expected
classifications were added to metadata after independent responses were fixed, so 7/7
agreement alone cannot validate fixture quality; (d) CF-05 confidence disagreement
reflected undefined special-classification confidence semantics in v2.0.0, clarified in
v2.0.1; (e) agreement on synthetic fixtures does not prove future live-artifact
agreement. Every live severity dispute still follows the adjudication protocol, and
only evidence—not majority voting—decides the result.
