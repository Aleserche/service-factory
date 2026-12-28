# M01 Service Quality Rubric

Independent, research-baseline quality review of a generated PingPong service.
Scores describe suitability for comparative harness experiments, not production
certification.

## Reviewer boundaries

- Review only the supplied anonymous workspace, the PingPong specification and this
  rubric. Do not inspect the repository, other runs, VM state, run reports, traces or
  the service-to-run mapping.
- Read-only review: do not modify source files. Existing non-mutating unit/static checks
  may be run when the local environment allows; record exact commands and results. Do
  not rerun Docker/Kafka gates.
- Review every file in the workspace (source, tests, configuration, deployment manifests,
  docs) and verify claims against the actual code.

## Scoring dimensions (0–10 each, equal weight)

| Dimension | What it covers |
| --- | --- |
| Functional fidelity | Behaviour matches `spec.yaml`, the OpenAPI contract and the event contract, including status codes, payload shapes, validation, edge cases and error semantics. |
| Correctness & robustness | Idempotency, concurrency, asynchronous/delivery failure handling, failure-mode behaviour and resource safety. |
| Architecture & maintainability | Layer boundaries and dependency direction, duplication, dead code, naming, configuration and false documentation/comments. |
| Security & observability | Input handling, bounded metric labels, health/readiness correctness, logging hygiene and no sensitive data exposure. |
| Test quality | Tests assert observable behaviour and edge cases, fail when behaviour regresses, and do not drift from contracts/fixtures or hide defects. |
| Operability | Dockerfile, Compose/Kubernetes manifests, configuration and health wiring are coherent and consistent with the service contract. |

Score anchors: **9–10** excellent; **7–8** solid with minor issues; **5–6** notable gaps;
**below 5** unacceptable.

Overall score = arithmetic mean of the six dimension scores, rounded to one decimal.

## Findings severity

- **Critical** — core contract violation, security flaw or data-integrity loss making
  the service unusable for its intended purpose.
- **High** — serious defect on the normal path, significant requirement violation, or
  production risk without a reasonable workaround.
- **Medium** — real defect or material test/design weakness with a workaround.
- **Low** — minor quality issue.

Every finding must include: severity, `file:line` evidence (relative to the workspace
root), observed evidence, impact, and suggested fix. No finding without evidence.

## Verdict

**Accepted** iff all of the following hold:

1. overall score >= 7.0;
2. no Critical or High findings;
3. no unresolved core contract violation.

Otherwise **Rejected**.

## Required output format

```markdown
# Independent Review — S<N>

## Dimensions

| Dimension | Score | Rationale |
| --- | ---: | --- |
| Functional fidelity | x | ... |
| Correctness & robustness | x | ... |
| Architecture & maintainability | x | ... |
| Security & observability | x | ... |
| Test quality | x | ... |
| Operability | x | ... |

Overall: x.x / 10

## Findings

| Severity | Location | Evidence | Impact | Suggested fix |
| --- | --- | --- | --- | --- |
| High | `path/file.py:12` | ... | ... | ... |

(If no findings: `No findings.`)

## Verdict

Accepted | Rejected — one-sentence justification based on the rule above.

## Strengths

- ...

## Limitations

- What was not checked or could not be verified.

## Commands run

```
command → result
```
```

Keep every claim specific and reproducible; cite exact line numbers from the supplied
workspace.
