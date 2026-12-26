# Recurring code-review checks

Use these checks on each change. They come from E01 review findings.

## Metrics
- Separate cumulative counters and histograms from per-run snapshot families when you merge metrics across CLI invocations.
- Do not double-count repeated decisions or commands. Do not keep a stale terminal outcome.
- Assert the latest terminal outcome and exactly one duration observation per run.

## Coverage tests
- Assert label values for `stage`, `adapter`, `mode`, `status`, and `outcome`.
- Assert zero-valued samples where the contract requires them. Do not check family presence only.

## CLI and validation negative paths
- Cover blank, whitespace-only, and conflicting arguments.
- Cover a missing run or artifact.
- Cover an unreadable, corrupt, or newer-version store.
- For each failure, assert a non-zero exit, redacted stderr, and no DB, metrics, or trace mutation.
- Parse timestamps to prove real validity. Do not check the format with a regex only.
- Reject blank identifiers.

## Modes and transports
- Give each adapter and mode named in `Done when` at least one end-to-end test through a real transport stub (for example, a local OpenAI-compatible HTTP server).
- Use injected fakes only for internal branches.

## Redaction
- Scan persisted files and CLI output for configured secrets and private addresses.
- Keep raw prompts and responses out of the trace.
