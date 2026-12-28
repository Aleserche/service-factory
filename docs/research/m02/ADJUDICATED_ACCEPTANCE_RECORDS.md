# Adjudicated acceptance records — M02 severities applied to M01 re-evaluation services

Original records remain unchanged in
`docs/research/m01-reevaluation/acceptance-records.md` / `.json`. This file is an
independent adjudicated view under the same frozen M01 rubric v1 and the M02 documented
operational assumptions.

| Label | Model | Run ID | Snapshot digest | Original score | Original High | Original verdict | Adjudicated NEW-01 | Adjudicated High | Adjudicated verdict |
| --- | --- | --- | --- | ---: | ---: | --- | --- | ---: | --- |
| R1 | DeepSeek V4.1 Flash 1214 | `20261228T184403Z-pingpong-9ceec0` | `sha256:c63dfc8beb53adfc474c94a51e0201fae95c362ca1a42b15b7fa75471b585182` | 7.0 | 0 | Accepted | High | 1 | **Rejected** |
| R2 | Muse Ember 1.1 | `20261228T184403Z-pingpong-210c82` | `sha256:5d44aebb6cae4be6fe6625fc6e89b21de9e2efe59cafa12405b5328014f21358` | 6.8 | 1 | Rejected | High | 1 | **Rejected** |
| R3 | Hy4.1 Flash | `20261228T184403Z-pingpong-60924b` | `sha256:3fe19ce79672b44fa1a582db9ef38839c9640277aa5a9b8a21ea851e272e86fd` | 7.2 | 0 | Accepted | High | 1 | **Rejected** |

Adjudicated cohort: reviewed 3; accepted 0; rejected 3; acceptance rate 0/3.

Per-service adjudicated record fields:

- **R1:** factory SHA `a0bbe78db08181f44c2cc524843445c4880f2411`; original review evidence
  R1 SHA-256 `sha256:bc46e3c371a0e2166ea88a98f6a52fb290cbc255a547566530f762cb0faf74fc`;
  original dimensions unchanged (mean 7.0); original findings 6 Medium/2 Low; adjudication
  adds confirmed shared finding NEW-01 as High (source `worker-pool-probe-starvation`),
  evidence A1/A2/A3 and local reproduction; rule checks: overall >=7.0 true,
  zero Critical true, zero High false, no unresolved core contract violation true;
  final verdict Rejected.
- **R2:** factory SHA as above; original review evidence R2 SHA-256
  `sha256:96d236bd4350b3a954d701e82f66403684ffd8b55d61b4d5d9cce37f2d0c8fa6`;
  dimensions mean 6.8; original findings 1 High/5 Medium/2 Low; adjudication confirms
  NEW-01 High (consistent with original R2 High); rule checks overall >=7.0 false,
  zero Critical true, zero High false, no unresolved core contract violation true;
  final verdict Rejected.
- **R3:** factory SHA as above; original review evidence R3 SHA-256
  `sha256:9c7e57765ee5f803152ef721b217804e367fbf47e04e6bf3519d3a9047ae3333`;
  dimensions mean 7.2; original findings 6 Medium/3 Low; adjudication adds confirmed
  shared finding NEW-01 as High; rule checks overall >=7.0 true, zero Critical true,
  zero High false, no unresolved core contract violation true; final verdict Rejected.

Rubric SHA-256: `sha256:623647773652576e66f64c504339ca888c7a71c4794a8d60ddccbaa6de5c0c6f`.
Adjudication artifact digest and assumptions: see `ADJUDICATION_REPORT.md`.
Economic restatement: generation-only estimated total `$0.078778409`; cost per
adjudicated accepted service unavailable (0 accepted); review/adjudication/total
pipeline monetary cost unavailable.
