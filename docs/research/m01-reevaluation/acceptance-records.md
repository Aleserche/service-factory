# Acceptance records — M01 re-evaluation

| Label | Model | Run ID | Snapshot digest | Score | Critical/High | Verdict | Accepted |
| --- | --- | --- | --- | ---: | ---: | --- | --- |
| R1 | DeepSeek V4.1 Flash 1214 | `20261228T184403Z-pingpong-9ceec0` | `sha256:c63dfc8beb53adfc474c94a51e0201fae95c362ca1a42b15b7fa75471b585182` | 7.0 | 0/0 | **Accepted** | yes |
| R2 | Muse Ember 1.1 | `20261228T184403Z-pingpong-210c82` | `sha256:5d44aebb6cae4be6fe6625fc6e89b21de9e2efe59cafa12405b5328014f21358` | 6.8 | 0/1 | **Rejected** | no |
| R3 | Hy4.1 Flash | `20261228T184403Z-pingpong-60924b` | `sha256:3fe19ce79672b44fa1a582db9ef38839c9640277aa5a9b8a21ea851e272e86fd` | 7.2 | 0/0 | **Accepted** | yes |

Reviewed services: **3**; accepted: **2**; rejected: **1**; acceptance rate among reviewed services: **2/3**.

Factory SHA: `a0bbe78db08181f44c2cc524843445c4880f2411` · Rubric SHA-256: `sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f` · Experiment manifest SHA-256: `sha256:46d5f362dda2c6813893c172336fdd1d5acb958a23c11f386da2c8f9fa76e486`.

Original M01 verdicts remain unchanged (0/3 Accepted). Acceptance records bind each verdict to the reviewed snapshot digest, factory SHA, rubric digest, run ID, reviewer identity, review evidence digest and final decision.

## Binding details

### R1 — DeepSeek V4.1 Flash 1214 — Accepted

- Run ID: `20261228T184403Z-pingpong-9ceec0`
- Snapshot digest: `sha256:c63dfc8beb53adfc474c94a51e0201fae95c362ca1a42b15b7fa75471b585182` (find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum (workspace excluding .factory))
- Factory SHA: `a0bbe78db08181f44c2cc524843445c4880f2411`
- Rubric SHA-256: `sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f`
- Reviewer: m01-reeval-independent-reviewer (final-reviewer agent, fresh isolated context, openai/gpt-6.2-sol); session `ses_d42007245ffeqeOlsp7VH5Z5hD`
- Review evidence: `docs/research/m01-reevaluation/reviews/R1.md` SHA-256 `sha256:bc46e3c371a0e2166ea88a98f6a52fb290cbc255a547566530f762cb0faf74fc`
- Scores: {'Architecture & maintainability': 8.0, 'Correctness & robustness': 6.0, 'Functional fidelity': 8.0, 'Operability': 7.0, 'Security & observability': 6.0, 'Test quality': 7.0}; overall 7.0
- Findings: {'Low': 2, 'Medium': 6}
- Rule checks: {'overall_score_ge_7_0': True, 'zero_critical_findings': True, 'zero_high_findings': True, 'no_unresolved_core_contract_violation': True}
- Final verdict: **Accepted**

### R2 — Muse Ember 1.1 — Rejected

- Run ID: `20261228T184403Z-pingpong-210c82`
- Snapshot digest: `sha256:5d44aebb6cae4be6fe6625fc6e89b21de9e2efe59cafa12405b5328014f21358` (find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum (workspace excluding .factory))
- Factory SHA: `a0bbe78db08181f44c2cc524843445c4880f2411`
- Rubric SHA-256: `sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f`
- Reviewer: m01-reeval-independent-reviewer (final-reviewer agent, fresh isolated context, openai/gpt-6.2-sol); session `ses_d42007244ffeU7mJOPrCOcoRl0`
- Review evidence: `docs/research/m01-reevaluation/reviews/R2.md` SHA-256 `sha256:96d236bd4350b3a954d701e82f66403684ffd8b55d61b4d5d9cce37f2d0c8fa6`
- Scores: {'Architecture & maintainability': 8.0, 'Correctness & robustness': 6.0, 'Functional fidelity': 8.0, 'Operability': 6.0, 'Security & observability': 6.0, 'Test quality': 7.0}; overall 6.8
- Findings: {'High': 1, 'Low': 2, 'Medium': 5}
- Rule checks: {'overall_score_ge_7_0': False, 'zero_critical_findings': True, 'zero_high_findings': False, 'no_unresolved_core_contract_violation': True}
- Final verdict: **Rejected**

### R3 — Hy4.1 Flash — Accepted

- Run ID: `20261228T184403Z-pingpong-60924b`
- Snapshot digest: `sha256:3fe19ce79672b44fa1a582db9ef38839c9640277aa5a9b8a21ea851e272e86fd` (find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum (workspace excluding .factory))
- Factory SHA: `a0bbe78db08181f44c2cc524843445c4880f2411`
- Rubric SHA-256: `sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f`
- Reviewer: m01-reeval-independent-reviewer (final-reviewer agent, fresh isolated context, openai/gpt-6.2-sol); session `ses_d42007243ffeelF9JdU7Q81KbK`
- Review evidence: `docs/research/m01-reevaluation/reviews/R3.md` SHA-256 `sha256:9c7e57765ee5f803152ef721b217804e367fbf47e04e6bf3519d3a9047ae3333`
- Scores: {'Architecture & maintainability': 8.0, 'Correctness & robustness': 7.0, 'Functional fidelity': 8.0, 'Operability': 7.0, 'Security & observability': 6.0, 'Test quality': 7.0}; overall 7.2
- Findings: {'Low': 3, 'Medium': 6}
- Rule checks: {'overall_score_ge_7_0': True, 'zero_critical_findings': True, 'zero_high_findings': True, 'no_unresolved_core_contract_violation': True}
- Final verdict: **Accepted**
