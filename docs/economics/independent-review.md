# Independent economic observability review

## Scope and method

An independent reviewer agent in an isolated context reviewed the branch against
`origin/master`, using `docs/economics/metrics-spec.md` as the accounting specification and
the original economic-observability requirements. Follow-up and final verification rounds
ran on `opencode-go/deepseek-v4.1-flash#max`. The reviewer inspected code paths and ran
deterministic probes/tests only; no paid provider calls were made.

## Initial review and disposition

The first review required fixes: 3 Critical, 11 Important and 2 Minor findings. All were
resolved with regression coverage:

- **Mixed v1→v2 resume and replay safety**: durable migration state, pre-upgrade
  `legacy_model_calls` snapshots, v1 zero-token ambiguity handling, and backup of
  unrecoverable older-v2 resume recoveries as synthetic unknown-billing proxies.
- **Billing uncertainty**: unresolved interrupted billing is excluded from accounted cost
  while tariff estimates stay separate; subscription-omitted prices are unavailable (not
  free), and zero allocation cannot hide a positive marginal charge.
- **Legacy provenance and coverage**: legacy proxies are estimated/unverified, excluded
  from complete cost even under free/local pricing, and block Tokens per Successful
  Service with `physical_coverage_unverified`.
- **Time and gates**: unfinished spans keep time partial; stale metrics cannot understate
  completed stage spans; release spans are recorded or unavailable; gate-group keys use
  the inserted span id so concurrent/repeated executions cannot collide.
- **Usage normalization**: provider/scripted usage preserves partial fields, validates
  subsets and signed 64-bit bounds, rejects lax JSON coercions and non-finite cost, and
  never treats missing/failed usage as synthetic zero.
- **Counters**: durable `counter_events`, checkpoint seeding, replay idempotency keys
  (including migration/deduplication of older `schema_retry` rows), and repair-cycle
  predicates.
- **Context/KPIs**: kind-keyed context units reconciled with request estimates, ratio
  provenance, duplicate cohort rejection, partial by-model completeness, and cost KPI
  coverage on all results.
- **Optional economics failures**: invalid pricing/acceptance inputs warn on stderr without
  changing run or approval outcomes.
- **Provenance export**: unsafe paths/URLs and sensitive labels are replaced with
  deterministic distinct pseudonyms `redacted_reference_<digest>` in a reserved namespace;
  per-run pseudonyms are preserved in cohort reports for stable cross-artifact correlation,
  and raw identifiers are never emitted.

## Follow-up residuals found and fixed

Subsequent verification rounds found and closed these edge cases:

1. Migrating a database already written by an intermediate v2 revision needed a durable
   boundary/inference path, pending-call snapshots and a fresh-v2 boundary `0` to avoid
   losing legacy consumption or counting replay rows.
2. Existing migration-state rows needed unrecoverable-attempt recomputation when the new
   column was added, while ignoring logical calls already preserved by the legacy snapshot
   to prevent double counting.
3. Older `schema_retry` events needed idempotency keys and safe duplicate cleanup.
4. Distinct unsafe identifiers needed distinct pseudonyms without merging accounting
   groups, and a literal value equal to a generated pseudonym needed re-pseudonymization.
5. Scripted usage merges needed full Pydantic validation, strict integer/number types,
   subset checks, storage bounds, finite cost checks and overflow handling.
6. Pricing arithmetic overflow must produce `cost_overflow`/null conversion rather than
   `Infinity` in JSON artifacts.

## Final verification

Final independent verification reported **Ready to merge: Yes**, with all Critical/Important
findings resolved and no new regressions. It independently checked the migration paths,
synthetic unrecoverable proxies, strict usage/cost validation, overflow handling, legacy
cost exclusion, stable pseudonyms, and JSON serialization without `Infinity`.

Local verification at the final commit:

- `make check`: 1091 passed, 23 deselected; Ruff format/check, `ty`, import-linter, and
  ratchet contract checks passed.
- `make ratchet`: 106 passed.
- `uv run python scripts/scan_published.py docs/economics docs/live-runs/economics`: pass.
- Historical reports were regenerated from local v1 run stores without new model calls;
  their legacy estimates and unavailable values remain documented in
  `docs/live-runs/economics/README.md`.

The branch was not merged or pushed. Remaining unavailable-by-design fields are documented
in `docs/economics/limitations.md`.
