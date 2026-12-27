# Economic observability

Deterministic economic accounting for Service Factory runs: physical provider requests,
normalized token usage, versioned pricing, context amplification, crash/resume safety,
failed-run accounting and cohort KPIs.

## Documents

- [Metrics specification](metrics-spec.md) — accounting model, semantics, formulas and
  artifact schema.
- [Metrics dictionary](metrics-dictionary.json) — machine-readable metric definitions.
- [Gap analysis](gap-analysis.md) — current-state audit and implementation gaps.
- ADRs:
  - [0001 — append-only economic ledger](adr/0001-ledger-first-model-api-accounting.md)
  - [0002 — pricing separated from usage](adr/0002-pricing-separated-from-usage.md)
  - [0003 — deterministic context measurement](adr/0003-context-measurement-proxy.md)
  - [0004 — attempt and KPI semantics](adr/0004-attempt-kpi-semantics.md)
- [Known limitations](limitations.md)
- [Historical live-run analysis](../live-runs/economics/README.md)
- [Independent review disposition](independent-review.md)

## Artifacts

Every run directory receives `economics.json` and `economics.md` beside
`report.json`/`metrics.json`. Cohort reports are produced by:

```bash
uv run python scripts/economics_report.py --runs-dir runs --mode live \
  --attribution docs/live-runs/economics/model-attribution.json \
  --output-json cohort.json --output-md cohort.md
```

or via `factory economics [RUN_ID ...]` with optional `--pricing`, `--acceptance`,
`--attribution`, `--quality-threshold`, `--json` and `--md`.

Pricing catalog and independent acceptance are external inputs; no prices or acceptance
claims are embedded in the repository.
